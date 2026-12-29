import asyncio
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.runner import Runner
from openjiuwen.harness import create_deep_agent

from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import build_code_normal_sections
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
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import build_work_normal_sections
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.common import paths
from jiuwenswarm.common.team_memory_binding import team_memory_key
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key
from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server.runtime import extension_package_manager as packages
from jiuwenswarm.server.runtime import managed_memory_http as managed
from jiuwenswarm.server.runtime.agent_adapter import interface_code, interface_deep
from jiuwenswarm.server.runtime.memory_portal import get_memory_portal_service
from jiuwenswarm.server.runtime.session.session_metadata import (
    get_session_equipment,
    save_session_equipment,
)


def test_optional_plugin_package_config_requires_mapping(tmp_path):
    assert packages.read_plugin_package_config(tmp_path) == {}
    path = tmp_path / "config.yaml"
    path.write_text("identity_user: local-tester\n", encoding="utf-8")
    assert packages.read_plugin_package_config(tmp_path) == {"identity_user": "local-tester"}
    path.write_text("- invalid\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Plugin configuration must be a mapping"):
        packages.read_plugin_package_config(tmp_path)


def test_saved_memory_selection_is_dropped_after_uninstall():
    session_id = "saved-memory-uninstalled"
    params = {"mode": "agent.work.normal"}
    plugin.ensure_memory_plugin_installed()
    save_session_equipment(session_id, plugin_names=[plugin.MEMORY_PLUGIN_ID])
    assert plugin.default_memory_plugins(session_id, params, []) == [plugin.MEMORY_PLUGIN_ID]

    packages.uninstall_plugin_package({"id": plugin.MEMORY_PLUGIN_ID})

    assert plugin.default_memory_plugins(session_id, params, []) == []
    # The session snapshot is left untouched; only the default selection filters it.
    assert get_session_equipment(session_id)["plugin_names"] == [plugin.MEMORY_PLUGIN_ID]


def test_saved_memory_uninstall_keeps_other_plugins():
    session_id = "saved-memory-with-other-plugin"
    plugin.ensure_memory_plugin_installed()
    save_session_equipment(session_id, plugin_names=[plugin.MEMORY_PLUGIN_ID, "other-plugin"])
    packages.uninstall_plugin_package({"id": plugin.MEMORY_PLUGIN_ID})

    assert plugin.default_memory_plugins(
        session_id, {"mode": "agent.work.normal"}, [],
    ) == ["other-plugin"]


@pytest.mark.parametrize("settings,env_mode,mode", [
    ({}, "", "sdk"),
    ({"base_url": "http://127.0.0.1:8137"}, "", "http"),
    ({"mode": "sdk", "connection": "local"}, "http", "local"),
    ({"mode": " LOCAL ", "base_url": "http://127.0.0.1:8137"}, "http", "local"),
    ({}, "local", "local"),
])
def test_bundled_and_builtin_memory_agree_on_local_mode(monkeypatch, settings, env_mode, mode):
    monkeypatch.setenv("JIUWEN_MEMORY_MODE", env_mode)
    monkeypatch.delenv("JIUWEN_MEMORY_BASE_URL", raising=False)
    config = {"memory": {"builtin": {"jiuwen": settings}}}
    assert get_jiuwen_builtin_mode(config) == mode
    assert plugin.plugin_uses_local_memory(settings) == (mode == "local")


@pytest.mark.parametrize("install_id", [None, "  ", "jiuwenswarm-test"])
@pytest.mark.parametrize("supported", [False, True])
def test_local_memory_plugin_resolution_and_public_settings(monkeypatch, install_id, supported):
    from jiuwenswarm.agents.harness.common.memory import local_connection

    monkeypatch.setattr(plugin, "is_enterprise", lambda: False)
    monkeypatch.setattr(plugin, "supports_local_memory", lambda: supported)
    monkeypatch.setattr(jiuwen_rail_builder, "supports_local_memory", lambda: supported)
    host = {"memory": {"builtin": {"jiuwen": {
        "connection": "local", "install_id": install_id, "project": "integration-project",
    }}}}
    package = {"mode": "http", "base_url": "http://127.0.0.1:8137"}
    monkeypatch.setattr(managed, "get_config", lambda: host)
    monkeypatch.setattr(managed, "_bundled_memory_plugin_settings", lambda _: (package, {}))
    configured = bool(install_id and install_id.strip())
    assert managed.bundled_memory_uses_local(host)
    assert managed.bundled_memory_available(host) == (configured and supported)
    assert managed.public_memory_plugin_settings() == {
        "mode": "local", "configured": configured, "supported": supported,
    }
    if configured and supported:
        monkeypatch.setattr(local_connection, "ensure_local_memory_connection", lambda *_: {
            "connection": "local", "install_id": install_id, "project": "integration-project",
        })
        assert plugin.resolve_memory_plugin_options(host, package, {}) == {
            "connection": "local", "install_id": install_id, "project": "integration-project",
        }
    else:
        error = "does not support Swarm Local memory" if not supported else "jiuwen-memory connect jiuwenswarm"
        with pytest.raises(ValueError, match=error):
            plugin.resolve_memory_plugin_options(host, package, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("install_id", ["", "jiuwenswarm-test"])
async def test_unavailable_local_plugin_does_not_block_chat(tmp_path, monkeypatch, explicit, install_id):
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    host = {"memory": {"plugin": {"default_enabled": True}, "builtin": {"jiuwen": {
        "mode": "local", "install_id": install_id,
    }}}}
    monkeypatch.setattr(plugin, "get_config", lambda: host)
    monkeypatch.setattr(managed, "_bundled_memory_plugin_settings", lambda _: ({}, {}))
    monkeypatch.setattr(jiuwen_rail_builder, "supports_local_memory", lambda: not install_id)
    plugin.ensure_memory_plugin_installed()
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter._config_base_cache = host
    load = AsyncMock()
    monkeypatch.setattr(adapter, "_load_plugins_for_request", load)
    for name in ("_unload_plugins_for_request", "_unload_agent_template_for_request", "_load_agent_template_for_request"):
        monkeypatch.setattr(adapter, name, AsyncMock())

    @asynccontextmanager
    async def transition(*args, **kwargs):
        yield

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.plugin_runtime.get_plugin_runtime_manager",
        lambda _: SimpleNamespace(transition=transition),
    )
    params = {"mode": "agent.work.normal"}
    if explicit:
        params["plugin_names"] = [plugin.MEMORY_PLUGIN_ID]
    response = await adapter._ensure_chat_extensions(SimpleNamespace(
        params=params, session_id="unconfigured-memory", request_id="first-turn", channel_id="web", metadata={},
    ))
    assert response is None
    assert load.await_args.args[0]["plugin_names"] == []
    assert get_session_equipment("unconfigured-memory")["plugin_names"] == [plugin.MEMORY_PLUGIN_ID]


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [False, True])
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


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,adapter_type", [
    ("agent", interface_deep.JiuWenSwarmDeepAdapter),
    ("code", interface_code.JiuwenSwarmCodeAdapter),
])
async def test_bundled_plugin_recall_writeback_and_explicit_disable(
    mode, adapter_type, tmp_path, monkeypatch, memory_service,
):
    url, requests = memory_service
    marker = "violet-otter-713"
    options = {"mode": "sdk", "base_url": "http://127.0.0.1:1"}
    monkeypatch.setattr(managed.managed_memory_http, "connection_options", lambda: {"base_url": url})
    memory_running = True
    monkeypatch.setattr(managed.managed_memory_http, "status", lambda: {"running": memory_running})
    config = {
        "react": {},
        "modes": {"agent": {"memory": {"enabled": True}}, "code": {"memory": {"enabled": True}}},
        "memory": {"engine": "both", "mode": "local", "external": {"provider": "jiuwen"}, "builtin": {
            "provider": "jiuwen", "jiuwen": options,
        }},
    }
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    for module in (plugin, interface_deep, interface_code):
        monkeypatch.setattr(module, "get_config", lambda: config)
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None)
    plugin.ensure_memory_plugin_installed()
    installed = packages.resolve_plugin_dir(plugin.MEMORY_PLUGIN_ID)
    assert installed.parent.name == "built_in"
    assert installed.samefile(paths.get_agent_workspace_dir() / "plugins/plugin_packages/built_in" / plugin.MEMORY_PLUGIN_ID)
    seen_messages = []

    async def fake_model(self, messages, **kwargs):
        seen_messages.append("\n".join(str(message.content) for message in messages))
        return AssistantMessage(content="A deterministic reply.")

    monkeypatch.setattr(Model, "invoke", fake_model)
    model = Model(model_client_config=ModelClientConfig(
        client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1",
    ), model_config=ModelRequestConfig(model="memory-plugin-test"))
    adapter = adapter_type()
    session_id = f"memory-test-{mode}"
    project_dir = tmp_path / "workspace"
    project_dir.mkdir()
    adapter._parent_session_id = session_id
    adapter._session_instance_mode = "agent.code.normal" if mode == "code" else "agent.work.normal"
    adapter._agent_workspace_dir = str(project_dir)
    adapter._workspace_dir = str(project_dir)
    adapter._project_dir = str(project_dir)
    adapter._config_base_cache = config
    adapter._config_cache = config["react"]
    adapter._model, adapter._default_model_name = model, "memory-plugin-test"
    adapter._instance = create_deep_agent(
        model=model, workspace=str(project_dir), auto_create_workspace=False,
        enable_task_loop=False, add_general_purpose_agent=False, enable_read_image_multimodal=False,
        system_prompt_sections=build_code_normal_sections() if mode == "code" else build_work_normal_sections("cn"),
    )

    async def select(*, rejected=False, **params):
        response = await adapter._ensure_chat_extensions(SimpleNamespace(
            params={"mode": mode, **params}, session_id=session_id,
            request_id="memory-test", channel_id="web", metadata={},
        ))
        if rejected:
            assert response is not None
            assert "equipment change rejected at non-fresh turn" in str(response.payload)
        else:
            assert response is None, getattr(response, "payload", None)

    coding_scene = mode == "code" and find_spec("jiuwen_memory_adapter.jiuwenswarm.coding_memory") is not None
    tool = "agent_memory_coding_memory_search" if coding_scene else "agent_memory_search"

    write_release = asyncio.Event()
    await Runner.start()
    try:
        await adapter._instance.ensure_initialized()
        await adapter._handle_memory_rail_by_config(mode)
        await adapter._handle_external_memory_rail_by_config()
        assert adapter._memory_rail is None
        assert adapter._external_memory_rail is None
        assert getattr(adapter, "_coding_memory_rail", None) is None
        await select()
        assert get_session_equipment(session_id)["plugin_names"] == [plugin.MEMORY_PLUGIN_ID]
        binding = adapter.get_plugin_runtime_manager().bindings[plugin.MEMORY_PLUGIN_ID]
        assert len(binding.runtime.resources) == 1
        rail = binding.runtime.resources[0]
        assert adapter._instance.find_rail_by_name(type(rail).__name__) is rail
        assert adapter._instance.ability_manager.get(tool) is not None
        builder = adapter._instance.system_prompt_builder
        memory_section = builder.get_section("memory_read_write")
        assert memory_section is not None
        assert not builder.has_section("external_memory")
        assert not any(name.startswith("jiuwen_coding_memory.") for name in builder.get_all_sections())

        adapter._instance.configure(replace(adapter._instance.deep_config, rails=[]))
        builder = adapter._instance.system_prompt_builder
        assert not builder.has_section("memory_read_write")
        query = "What should we remember?"
        await adapter._instance.invoke({"query": query, "conversation_id": session_id})
        assert builder.has_section("memory_read_write")
        assert memory_section.render(builder.language) in seen_messages[-1]
        assert marker in seen_messages[-1]
        recalled_count = seen_messages[-1].count(marker)
        await select(plugin_names=[])
        assert get_session_equipment(session_id)["plugin_names"] == []
        assert adapter._instance.find_rail_by_name(type(rail).__name__) is None
        assert adapter._instance.ability_manager.get(tool) is None
        assert not builder.has_section("memory_read_write")
        writes = [(path, body) for path, body in requests if path in {"/v1/add", "/v1/batch_add"}]
        assert len(writes) == 1
        path, body = writes[0]
        if path == "/v1/batch_add":
            assert [item["content"] for item in body["items"]] == [query, "A deterministic reply."]
        else:
            assert body["content"] == f"user: {query}\nassistant: A deterministic reply."

        previous_request_count = len(requests)
        await select()
        await adapter._handle_memory_rail_by_config(mode)
        await adapter._handle_external_memory_rail_by_config()
        assert adapter.get_plugin_runtime_manager().bindings == {}
        assert adapter._memory_rail is None
        assert adapter._external_memory_rail is None
        assert getattr(adapter, "_coding_memory_rail", None) is None
        await adapter._instance.invoke({"query": "New turn after disabling memory", "conversation_id": session_id})
        await asyncio.sleep(0)
        assert len(requests) == previous_request_count
        assert seen_messages[-1].count(marker) == recalled_count
        await adapter._instance.invoke({"query": "New conversation", "conversation_id": f"{session_id}-fresh"})
        assert marker not in seen_messages[-1]
        assert len(requests) == previous_request_count
        memory_running = False
        await select(attach_goal=True, plugin_names=[plugin.MEMORY_PLUGIN_ID], rejected=True)
        assert get_session_equipment(session_id)["plugin_names"] == []
        await select(plugin_names=[plugin.MEMORY_PLUGIN_ID])
        assert adapter.get_plugin_runtime_manager().bindings == {}
        assert get_session_equipment(session_id)["plugin_names"] == [plugin.MEMORY_PLUGIN_ID]
        await select(attach_goal=True, plugin_names=[], rejected=True)
        assert get_session_equipment(session_id)["plugin_names"] == [plugin.MEMORY_PLUGIN_ID]
        await adapter._instance.invoke({"query": "Continue without memory", "conversation_id": session_id})
        assert "Continue without memory" in seen_messages[-1]
        assert len(requests) == previous_request_count

        memory_running = True
        await select(attach_goal=True, plugin_names=[plugin.MEMORY_PLUGIN_ID])
        assert adapter.get_plugin_runtime_manager().bindings == {}
        assert get_session_equipment(session_id)["plugin_names"] == [plugin.MEMORY_PLUGIN_ID]
        await select()
        assert adapter._instance.ability_manager.get(tool) is not None
        binding = adapter.get_plugin_runtime_manager().bindings[plugin.MEMORY_PLUGIN_ID]
        manager = adapter.get_plugin_runtime_manager()
        manager.close_timeout, manager.close_grace = 0.05, 0.5
        rail = binding.runtime.resources[0]
        write_started = asyncio.Event()
        write_stopped = asyncio.Event()

        async def slow_write(*args, **kwargs):
            write_started.set()
            try:
                await write_release.wait()
            finally:
                write_stopped.set()

        monkeypatch.setattr(rail._provider, "sync_turn", slow_write)
        await adapter._instance.invoke({"query": "Remember this", "conversation_id": session_id})
        await asyncio.wait_for(write_started.wait(), timeout=1)

        config["unrelated_setting"] = "updated"
        await select()
        assert manager.bindings[plugin.MEMORY_PLUGIN_ID] is binding

        config["memory"]["builtin"]["jiuwen"]["portal"] = {"enabled": True}
        await select()
        assert manager.bindings[plugin.MEMORY_PLUGIN_ID] is binding
        assert not write_stopped.is_set()
        await asyncio.wait_for(
            adapter._instance.invoke({"query": "Continue while writing", "conversation_id": session_id}),
            timeout=3,
        )
        assert "Continue while writing" in seen_messages[-1]

        config["memory"]["builtin"]["jiuwen"]["agent_id"] = "new-memory-identity"
        await select()
        assert write_stopped.is_set()
        assert manager.bindings[plugin.MEMORY_PLUGIN_ID] is not binding
        binding = manager.bindings[plugin.MEMORY_PLUGIN_ID]

        memory_running = False
        monkeypatch.setattr(managed.managed_memory_http, "connection_options", managed.ManagedMemoryHttp().connection_options)
        await select(attach_goal=True)
        assert adapter.get_plugin_runtime_manager().bindings[plugin.MEMORY_PLUGIN_ID] is binding
    finally:
        write_release.set()
        await adapter.get_plugin_runtime_manager().close()
        await Runner.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["sync", "extract"])
async def test_work_plugin_close_bounds_optional_memory_work(stage):
    from runpy import run_path

    from jiuwenswarm.server.runtime.agent_adapter.plugin_runtime import _close_resources

    plugin.ensure_memory_plugin_installed()
    package = packages.resolve_plugin_runtime_dir(plugin.MEMORY_PLUGIN_ID)
    work_lifecycle = run_path(str(package / "rails/memory_rail.py"))["_work_lifecycle"]
    lifecycle = []

    async def slow_operation(*args):
        lifecycle.append(stage)
        try:
            await asyncio.Future()
        finally:
            lifecycle.append(f"{stage} stopped")

    async def shutdown():
        lifecycle.append("shutdown")

    rail = work_lifecycle(object)()
    rail._provider = SimpleNamespace(on_session_end=slow_operation, shutdown=shutdown)
    rail._session_end_extract = stage == "extract"
    rail._initialized = True
    rail._sync_task = asyncio.create_task(slow_operation()) if stage == "sync" else None
    rail.attachment_manager = None
    binding = SimpleNamespace(runtime=SimpleNamespace(resources=[rail]), close_tasks={})

    await _close_resources(binding, timeout=0.05, grace=0.5)

    assert lifecycle == [stage, f"{stage} stopped", "shutdown"]
    assert not rail._initialized


@pytest.mark.asyncio
async def test_code_memory_unregistration_drains_only_after_last_owner(monkeypatch):
    from runpy import run_path

    from openjiuwen.harness.rails import JiuwenMemoryCodingRail

    plugin.ensure_memory_plugin_installed()
    package = packages.resolve_plugin_runtime_dir(plugin.MEMORY_PLUGIN_ID)
    lifecycle = run_path(str(package / "rails/memory_rail.py"))["_code_lifecycle"]
    provider = SimpleNamespace(is_available=lambda: True, get_tool_schemas=list, shutdown=AsyncMock())
    rail = lifecycle(JiuwenMemoryCodingRail)(provider)
    monkeypatch.setitem(rail.drain.__func__.__globals__, "_WRITE_CLOSE_TIMEOUT", 0.05)
    owner, child = SimpleNamespace(), SimpleNamespace()
    rail.init(owner)
    rail.init(child)
    write_started = asyncio.Event()
    write_stopped = asyncio.Event()
    write_release = asyncio.Event()

    async def slow_write():
        write_started.set()
        try:
            await write_release.wait()
        finally:
            write_stopped.set()

    rail._enqueue_write(slow_write)
    try:
        await asyncio.wait_for(write_started.wait(), timeout=1)
        rail.uninit(child)
        await asyncio.wait_for(rail.wait_closed(), timeout=1)
        assert not write_stopped.is_set()
        provider.shutdown.assert_not_awaited()

        rail.uninit(owner)
        await asyncio.wait_for(rail.wait_closed(), timeout=1)
        assert write_stopped.is_set()
        assert not rail._writes
        provider.shutdown.assert_awaited_once()
    finally:
        write_release.set()
        await rail.aclose()


@pytest.mark.asyncio
async def test_bundled_plugin_writes_and_recalls_across_active_sessions(tmp_path, monkeypatch):
    import os
    import re
    import sqlite3
    from contextlib import ExitStack, closing

    from jiuwen_memory.common.llm.llm_impl.openai_llm import OpenAILLM
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _agent_default_config

    profile_marker = "豆汁儿"
    daily_marker = "SEG"
    calls = []
    recalling = False

    def extraction_reply(self, messages, **kwargs):
        if recalling:
            return "[]"
        prompt = "\n".join(message.content for message in messages if message.role == "user")
        marker = min((value for value in (profile_marker, daily_marker) if value in prompt), key=prompt.index)
        source_id = re.search(r"\[ID:\s*([^\]]+)\]", prompt).group(1)
        is_daily = marker == daily_marker
        calls.append(marker)
        return json.dumps([{
            "source_id": source_id, "target": "event" if is_daily else "preference",
            "memory_class": "daily_memory" if is_daily else "user_profile", "project_fact": False,
            "tier": "episodic" if is_daily else "semantic", "confidence": 0.98,
            "content": "用户明天下午要上SEG评审会。" if is_daily else "用户的工作地点是北京，喜欢喝豆汁儿。",
            "title": "Scheduled review" if is_daily else "Tea preference", "tags": ["reminder" if is_daily else "tea"],
        }])

    def set_up_adapter(config, session_id):
        model = Model(model_client_config=ModelClientConfig(
            client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1",
        ), model_config=ModelRequestConfig(model="memory-document-test"))
        adapter = interface_deep.JiuWenSwarmDeepAdapter()
        adapter._parent_session_id = session_id
        adapter._agent_workspace_dir = str(tmp_path)
        adapter._workspace_dir = str(tmp_path)
        adapter._project_dir = str(tmp_path)
        adapter._config_base_cache = config
        adapter._config_cache = config["react"]
        adapter._model, adapter._default_model_name = model, "memory-document-test"
        adapter._instance = create_deep_agent(
            model=model, workspace=str(tmp_path), auto_create_workspace=False,
            enable_task_loop=False, add_general_purpose_agent=False, enable_read_image_multimodal=False,
        )
        return adapter

    from openjiuwen.core.foundation.llm import ToolCall

    questions = {
        "我喜欢喝什么？": ("agent_memory_read_md_file", "豆汁儿"),
        "SEG评审会": ("agent_memory_search", "SEG"),
    }
    tool_results = []

    async def chat_reply(self, messages, **kwargs):
        last = next(message for message in reversed(messages) if message.role in ("user", "tool"))
        if last.role == "tool":
            tool_results.append(last.content)
        elif last.role == "user" and last.content in questions:
            tool_name, _ = questions[last.content]
            args = {"query": last.content} if tool_name == "agent_memory_search" else {"md_filename": "USER.md"}
            return AssistantMessage(content="", tool_calls=[ToolCall(
                id=f"memory-recall-{len(tool_results)}", type="function", name=tool_name,
                arguments=json.dumps(args),
            )])
        return AssistantMessage(content="Understood.")

    monkeypatch.setattr(Model, "invoke", chat_reply)
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None)
    model_url = os.getenv("JW_TEST_MEMORY_LLM_URL")
    if not model_url:
        monkeypatch.setattr(OpenAILLM, "chat", extraction_reply)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    root = paths.get_agent_root_dir() / "memory" / "managed-http"
    sdk = _agent_default_config()
    sdk["globals"].update(
        embedder_dim=64, llm_base_url=model_url or "http://127.0.0.1:1",
        llm_model=os.getenv("JW_TEST_MEMORY_LLM_MODEL", "memory-document-test"),
        llm_api_key=os.getenv("JW_TEST_MEMORY_LLM_KEY", "test"),
    )
    sdk["embedder"] = {"default": {"target": "hashing", "params": {"tokenizer": "default"}}}
    options = {"mode": "sdk", "api_key": "", "sdk": sdk, "portal": {"enabled": True}}
    cfg = {"react": {}, "memory": {"builtin": {"provider": "jiuwen", "jiuwen": options}}}
    for module in (plugin, interface_deep, managed):
        monkeypatch.setattr(module, "get_config", lambda: cfg)
    plugin.ensure_memory_plugin_installed()

    with ExitStack() as cleanup:
        cleanup.callback(managed.managed_memory_http.stop)
        await asyncio.to_thread(managed.start_bundled_memory_http)
        adapters = []

        async def open_session(session_id):
            adapter = set_up_adapter(cfg, session_id)
            adapters.append(adapter)
            await adapter._instance.ensure_initialized()
            response = await adapter._ensure_chat_extensions(SimpleNamespace(
                params={"mode": "agent", "plugin_names": [plugin.MEMORY_PLUGIN_ID]},
                session_id=session_id, request_id=session_id, channel_id="web", metadata={},
            ))
            assert response is None, getattr(response, "payload", None)
            return adapter

        await Runner.start()
        try:
            for session_id, query in (
                ("profile-turn", "我的工作地点是北京，我爱喝豆汁儿"),
                ("daily-turn", "请记住：我明天下午要上SEG评审会"),
            ):
                writer = await open_session(session_id)
                await writer._instance.invoke({"query": query, "conversation_id": session_id})
                binding = writer.get_plugin_runtime_manager().bindings[plugin.MEMORY_PLUGIN_ID]
                await binding.runtime.resources[0].drain_pending_syncs()

            if not model_url:
                assert calls == [profile_marker, daily_marker]
            profile = (root / "USER.md").read_text(encoding="utf-8")
            assert "北京" in profile and profile_marker in profile
            assert any(daily_marker in path.read_text(encoding="utf-8") for path in root.glob("memory/**/daily_memory/*.md"))
            db_uri = (root / "memory/.shadow/shadow.db").as_uri() + "?mode=ro"
            with closing(sqlite3.connect(db_uri, uri=True)) as db:
                for marker in ("北京", profile_marker, daily_marker):
                    assert db.execute(
                        "SELECT 1 FROM memory_unit WHERE instr(unit_json, ?) > 0 LIMIT 1", (marker,),
                    ).fetchone() is not None

            portal = get_memory_portal_service()
            try:
                opened = await portal.open(cfg)
                if managed.supports_managed_memory_portal():
                    await _assert_managed_portal_lists_memories(opened, profile_marker, daily_marker)
                else:
                    assert opened["status"] == "unavailable"
                    assert opened["code"] == "dependency_unavailable"
            finally:
                await portal.close()

            recalling = True
            reader = await open_session("fresh-recall")
            for question, (tool_name, expected) in questions.items():
                assert reader._instance.ability_manager.get(tool_name) is not None
                previous_result_count = len(tool_results)
                await reader._instance.invoke({"query": question, "conversation_id": "fresh-recall"})
                assert len(tool_results) > previous_result_count, question
                assert expected in tool_results[-1], tool_results[-1]

        finally:
            for adapter in reversed(adapters):
                await adapter.get_plugin_runtime_manager().close()
            await Runner.stop()


async def _assert_managed_portal_lists_memories(opened, profile_marker, daily_marker):
    assert opened["status"] == "ready", opened
    assert opened["mode"] == "http"
    connection = managed.managed_memory_http.connection_options()
    address = connection["base_url"]
    assert opened["url"].startswith("/portal/#access=")
    assert connection["api_key"] not in json.dumps(opened)
    token = parse_qs(urlsplit(opened["url"]).fragment)["access"][0]
    async with httpx.AsyncClient(base_url=address, trust_env=False) as browser:
        assert (await browser.get("/portal/")).status_code == 200
        browser.headers.update({"Origin": address, "X-Memory-Portal-Browser": "1"})
        bootstrap = await browser.post("/portal/api/bootstrap", json={"token": token, "embedded": True})
        bootstrap.raise_for_status()
        browser.headers["X-Memory-Portal-Session"] = bootstrap.json()["session_token"]
        page = await browser.post("/v1/list", json={"extensions": {"personal": {}}})
        page.raise_for_status()
        listed = json.dumps(page.json()["items"], ensure_ascii=False)
        assert profile_marker in listed
        assert daily_marker in listed


@pytest.mark.parametrize("llm_config", ["echo", {"target": "echo"}])
def test_shared_sdk_rail_skips_invalid_extraction_model(llm_config, caplog):
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import build_jiuwen_memory_rail

    config = {"memory": {"builtin": {"jiuwen": {
        "mode": "sdk", "sdk": {"llm": {"default": llm_config}},
    }}}}
    assert build_jiuwen_memory_rail(config, shared_document_root=True) is None
    assert "SDK extraction requires a real model" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["team.code", "team.work"])
async def test_team_memory_plugin_mounts_and_detaches_shared_rail(mode, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from openjiuwen.harness.rails import JiuwenTeamMemoryRail

    from jiuwenswarm.agents.swarm.context import SwarmBuildContext
    from jiuwenswarm.agents.swarm.providers import team_memory
    from jiuwenswarm.common.team_memory_binding import team_memory_user_context

    config = {"memory": {"builtin": {"provider": "jiuwen"}}, "plugins": {
        plugin.MEMORY_PLUGIN_ID: {"mode": "sdk", "base_url": "https://unused.example.test"},
    }}
    monkeypatch.setattr(managed.managed_memory_http, "connection_options", lambda: {"base_url": "http://127.0.0.1:1"})
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    monkeypatch.setattr(plugin, "get_config", lambda: config)
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None)
    plugin.ensure_memory_plugin_installed()
    assert packages.resolve_plugin_dir(plugin.MEMORY_PLUGIN_ID).parent.name == "built_in"
    assert packages.resolve_plugin_runtime_dir(plugin.MEMORY_PLUGIN_ID).parent.name == "plugin_packages"
    session = "team-plugin-test"
    context = SwarmBuildContext(session_id=session, config=config, mode=mode, member_name="leader",
                                memory_team="team-key", memory_project="project-key")
    _, mount = team_memory.build_team_memory({}, context)
    assert context.extras["_coding_memory_rail"] is mount
    original_runtime = team_memory.PluginRuntimeServices
    hosts = []

    def capture_runtime(**kwargs):
        hosts.append(kwargs["services"]["memory_context"])
        return original_runtime(**kwargs)

    monkeypatch.setattr(team_memory, "PluginRuntimeServices", capture_runtime)
    original_build = team_memory._build_plugin_rail
    created = []

    def build(*args):
        rail = original_build(*args)
        rail._provider.initialize = AsyncMock()
        rail._provider.prefetch = AsyncMock(return_value="the remembered team fact")
        rail._provider.sync_turn = AsyncMock()
        rail._provider.shutdown = AsyncMock()
        created.append(rail)
        return rail

    monkeypatch.setattr(team_memory, "_build_plugin_rail", build)
    prompts = []

    async def fake_model(self, messages, **kwargs):
        prompts.append("\n".join(str(message.content) for message in messages))
        return AssistantMessage(content="Deterministic reply.")

    monkeypatch.setattr(Model, "invoke", fake_model)
    model = Model(model_client_config=ModelClientConfig(
        client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1",
    ), model_config=ModelRequestConfig(model="team-plugin-test"))
    search_tool = "team_memory_search" if supports_team_memory_membership() else "agent_memory_search"
    agents = []
    write_release = asyncio.Event()
    await Runner.start()
    try:
        for name in ("leader", "embedded-code-agent"):
            workspace = tmp_path / name
            workspace.mkdir()
            agent = create_deep_agent(
                model=model, workspace=str(workspace), rails=[mount], auto_create_workspace=False,
                enable_task_loop=False, add_general_purpose_agent=False, enable_read_image_multimodal=False,
            )
            agents.append(agent)
            query = "What did the team decide?"
            await agent.invoke({"query": query, "conversation_id": name,
                                "run": {"context": team_memory_user_context(None, query)}})
            assert "the remembered team fact" in prompts[-1]
            assert agent.ability_manager.get(search_tool) is not None
        leader, code = agents
        rail, = created
        host, = hosts
        assert host.team_agent == "main_agent"
        assert host.team_project == "project-key"
        assert dict(host.team_binding) == {
            "team": "team-key", "member": "leader", "sidebar": "code" if mode == "team.code" else "work",
        }
        assert isinstance(rail, JiuwenTeamMemoryRail)
        monkeypatch.setattr(
            "jiuwenswarm.agents.harness.common.memory.forbidden._get_memory_forbidden_config",
            lambda: {"enabled": True},
        )
        blocked = await rail._provider.handle_tool_call("team_memory_write", {"content": "password: example-secret"})
        assert json.loads(blocked) == {"success": False, "error": "Sensitive memory content blocked"}
        assert set(rail.attached_agents) == {leader, code}
        assert leader.find_rail_by_name(type(rail).__name__) is rail
        await rail.drain()
        assert rail._provider.sync_turn.await_count == 2
        sources_by_session = {
            name: call.kwargs["sources"]
            for name, call in zip(("leader", "embedded-code-agent"), rail._provider.sync_turn.await_args_list)
        }
        assert all(
            any(source["role"] == "user" and query in source["text"] for source in sources)
            for query, sources in zip(
                ("What did the team decide?", "What did the team decide?"),
                sources_by_session.values(),
            )
        ), sources_by_session

        write_started = asyncio.Event()
        close_order = []

        async def slow_write(*args, **kwargs):
            write_started.set()
            try:
                await write_release.wait()
            finally:
                await asyncio.sleep(0.02)
                close_order.append("write stopped")

        async def record_shutdown():
            close_order.append("provider closed")

        async def submit(agent, query):
            await agent.invoke({"query": query, "conversation_id": "pending-write",
                                "run": {"context": team_memory_user_context(None, query)}})

        # Exercise normal submission on one owner and a queued write from the other.
        rail._provider.shutdown.side_effect = record_shutdown
        rail._provider.sync_turn.side_effect = slow_write
        await submit(leader, "Remember the pending decision")
        await asyncio.wait_for(write_started.wait(), timeout=1)
        await submit(code, "Remember the follow-up decision")
        assert rail._provider.sync_turn.await_count == 3
        assert len(rail._writes) == 2

        original_close = rail.aclose

        async def close_with_short_budget():
            await original_close(timeout=0.05)

        monkeypatch.setattr(rail, "aclose", close_with_short_budget)
        plugin.persist_team_memory_selection(session, {"mode": mode, "plugin_names": []})
        await asyncio.wait_for(
            leader.invoke({"query": "Memory is now disabled", "conversation_id": "off"}), timeout=3,
        )
        assert "the remembered team fact" not in prompts[-1]
        assert get_session_equipment(session)["plugin_names"] == []
        assert all(agent.ability_manager.get(search_tool) is None for agent in agents)
        assert all(agent.find_rail_by_name(type(rail).__name__) is None for agent in agents)
        assert rail._provider.sync_turn.await_count == 3
        assert close_order == ["write stopped", "provider closed"]
        assert not rail._writes
        rail._provider.shutdown.assert_awaited_once()

        plugin.persist_team_memory_selection(session, {"mode": mode, "plugin_names": [plugin.MEMORY_PLUGIN_ID]})
        await leader.invoke({"query": "Memory is enabled again", "conversation_id": "on"})
        assert len(created) == 2
        assert "the remembered team fact" in prompts[-1]
    finally:
        write_release.set()
        for rail in created:
            await rail.aclose()
        await Runner.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["build", "register"])
async def test_team_memory_attachment_failure_does_not_mount_or_fall_back(monkeypatch, caplog, failure):
    from unittest.mock import Mock

    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder
    from jiuwenswarm.agents.harness.common.rails.memory_forbidden_rail import (
        MemoryForbiddenRail,
    )
    from jiuwenswarm.agents.swarm.providers import team_memory

    context = SwarmBuildContext(
        session_id="team-memory-attachment-failure", mode="team.work.normal", memory_team="team-key",
        config={"memory": {"builtin": {"provider": "jiuwen"}}},
    )
    forbidden, mount = team_memory.build_team_memory({}, context)
    assert isinstance(forbidden, MemoryForbiddenRail)
    monkeypatch.setattr(mount, "_enabled", lambda: True)
    legacy = Mock(side_effect=AssertionError("Team attachment must not fall back to legacy memory"))
    monkeypatch.setattr(jiuwen_rail_builder, "build_jiuwen_memory_rail", legacy)
    rail = SimpleNamespace(closed=False, attached_agents=(), before_invoke=AsyncMock(), aclose=AsyncMock())
    build = Mock(side_effect=RuntimeError("build failed")) if failure == "build" else Mock(return_value=rail)
    monkeypatch.setattr(team_memory, "_build_plugin_rail", build)
    agent = SimpleNamespace(register_rail=AsyncMock(side_effect=RuntimeError("registration failed")))

    await mount.before_invoke(SimpleNamespace(agent=agent))

    build.assert_called_once_with(context, agent, mount._enabled)
    assert "plugin attachment failed" in caplog.text
    assert mount._rail is None
    assert mount._close_pending is False
    assert context.extras["_coding_memory_rail"] is mount
    rail.before_invoke.assert_not_awaited()
    legacy.assert_not_called()
    if failure == "build":
        agent.register_rail.assert_not_awaited()
        rail.aclose.assert_not_awaited()
    else:
        agent.register_rail.assert_awaited_once_with(rail)
        rail.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_team_memory_reenable_waits_for_cancelled_close_request(monkeypatch):
    from runpy import run_path

    from openjiuwen.harness.rails import JiuwenTeamMemoryRail

    from jiuwenswarm.agents.swarm.providers import team_memory

    plugin.ensure_memory_plugin_installed()
    package = packages.resolve_plugin_runtime_dir(plugin.MEMORY_PLUGIN_ID)
    lifecycle = run_path(str(package / "rails/memory_rail.py"))["_team_lifecycle"]
    mount = team_memory.TeamMemoryPluginMount(SwarmBuildContext(session_id="team-memory-reenable"))
    enabled = False
    shutdown_started = asyncio.Event()
    shutdown_release = asyncio.Event()
    shutdown_finished = asyncio.Event()

    def is_enabled():
        return enabled

    async def shutdown():
        shutdown_started.set()
        await shutdown_release.wait()
        shutdown_finished.set()

    old = lifecycle(JiuwenTeamMemoryRail, is_enabled)(SimpleNamespace(shutdown=shutdown))
    mount._rail = old
    owner = SimpleNamespace()
    ctx = SimpleNamespace(agent=owner)
    replacement = SimpleNamespace(attached_agents=(owner,), before_invoke=AsyncMock())

    def build(*args):
        assert shutdown_finished.is_set()
        return replacement

    monkeypatch.setattr(mount, "_enabled", is_enabled)
    monkeypatch.setattr(team_memory, "_build_plugin_rail", build)
    disabling = asyncio.create_task(mount.before_invoke(ctx))
    reenable = None
    try:
        await asyncio.wait_for(shutdown_started.wait(), timeout=1)
        disabling.cancel()
        with pytest.raises(asyncio.CancelledError):
            await disabling
        assert old.closing
        enabled = True
        reenable = asyncio.create_task(mount.before_invoke(ctx))
        await asyncio.sleep(0)
        replacement.before_invoke.assert_not_awaited()
        shutdown_release.set()
        await asyncio.wait_for(reenable, timeout=1)
        assert old.closed
        assert mount._rail is replacement
        replacement.before_invoke.assert_awaited_once_with(ctx)
    finally:
        shutdown_release.set()
        await asyncio.gather(*(task for task in (disabling, reenable) if task is not None), return_exceptions=True)
        await old.aclose()


@pytest.mark.asyncio
async def test_team_memory_retries_failed_close_before_replacing_rail(monkeypatch):
    from runpy import run_path

    from openjiuwen.harness.rails import JiuwenTeamMemoryRail

    from jiuwenswarm.agents.swarm.providers import team_memory

    mount = team_memory.TeamMemoryPluginMount(SwarmBuildContext(session_id="team-memory-retry"))
    plugin.ensure_memory_plugin_installed()
    package = packages.resolve_plugin_runtime_dir(plugin.MEMORY_PLUGIN_ID)
    lifecycle = run_path(str(package / "rails/memory_rail.py"))["_team_lifecycle"]
    enabled = False
    monkeypatch.setattr(mount, "_enabled", lambda: enabled)
    shutdown = AsyncMock(side_effect=[RuntimeError("shutdown failed"), None])
    old = lifecycle(JiuwenTeamMemoryRail, mount._enabled)(SimpleNamespace(shutdown=shutdown))
    mount._rail = old
    owner = SimpleNamespace()
    ctx = SimpleNamespace(agent=owner)
    # An already mounted Rail from an older package has no closing property.
    replacement = SimpleNamespace(closed=False, attached_agents=(owner,), before_invoke=AsyncMock())

    def build_replacement(*args):
        assert old.closed
        return replacement

    monkeypatch.setattr(team_memory, "_build_plugin_rail", build_replacement)
    await mount.before_invoke(ctx)
    shutdown.assert_awaited_once()
    assert mount._rail is old
    assert not old.closing
    assert not old.closed

    enabled = True
    await mount.before_invoke(ctx)
    assert shutdown.await_count == 2
    assert mount._rail is replacement
    await mount.before_invoke(ctx)
    assert replacement.before_invoke.await_count == 2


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
    from runpy import run_path

    from jiuwen_memory_entry.http_server import __main__ as memory_http
    from openjiuwen.harness.rails import JiuwenMemoryCodingRail

    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import build_jiuwen_memory_provider
    from jiuwenswarm.server.runtime.agent_adapter.plugin_runtime import _close_resources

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
    plugin.ensure_memory_plugin_installed()
    package = packages.resolve_plugin_runtime_dir(plugin.MEMORY_PLUGIN_ID)
    lifecycle = run_path(str(package / "rails/memory_rail.py"))["_code_lifecycle"]
    rail = lifecycle(JiuwenMemoryCodingRail)(previous)
    replacement_write = None
    try:
        await previous.initialize()
        owner = SimpleNamespace(ability_manager=SimpleNamespace(add_ability=lambda *args: SimpleNamespace(added=False)))
        rail.init(owner)
        rail._enqueue_write(lambda: previous.sync_turn("first write", "old reply"))
        assert await asyncio.to_thread(old_started.wait, 2)

        binding = SimpleNamespace(runtime=SimpleNamespace(resources=[rail]), close_tasks={})
        await _close_resources(binding, timeout=0.05, grace=0.8)
        assert rail._closed and not old_finished.is_set()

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
        await rail.aclose()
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
            host = {"memory": {"builtin": {"jiuwen": {"mode": "http", **routing}}}}
            started = manager.start(host, plugin.memory_http_server_options(host, options, {}))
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
                live = plugin.resolve_memory_plugin_options(host, options, {})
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
async def test_workswarm_starts_built_in_memory_http_automatically(tmp_path, monkeypatch, startup_fails):
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    host = {"memory": {"builtin": {"jiuwen": {"user_id": "local-tester"}}}, "plugins": {plugin.MEMORY_PLUGIN_ID: {
        "mode": "sdk", "base_url": "https://unused.example.test", "api_key": "old-key",
        "sdk": {"globals": {"embedder_dim": 64}, "embedder": {"default": "hashing"}},
    }}}
    monkeypatch.setattr(managed, "get_config", lambda: host)
    monkeypatch.setattr(agent_ws_server, "reset_harness_packages_state", lambda: None)
    monkeypatch.setattr("jiuwenswarm.common.auth.remote_config.warm_up_in_background", lambda: None)
    if startup_fails:
        host["plugins"][plugin.MEMORY_PLUGIN_ID] = None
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
        if startup_fails:
            assert managed.public_memory_plugin_settings() == {"mode": "http", "managed_http": {"running": False}}
            return
        options = plugin.resolve_memory_plugin_options(host, {"mode": "sdk"}, host["plugins"][plugin.MEMORY_PLUGIN_ID])
        assert options["mode"] == "http"
        assert options["base_url"].startswith("http://127.0.0.1:")
        assert options["api_key"] != "old-key"
        assert options["identity_user"] == "local-tester"
        assert managed.public_memory_plugin_settings() == {
            "mode": "http", "managed_http": {"running": True, "base_url": options["base_url"]},
        }
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            response = await client.post(
                f"{options['base_url']}/v1/list",
                headers={"Authorization": f"Bearer {options['api_key']}"},
                json={"scope": {"org": "local", "user": "local-tester"}, "limit": 1},
            )
        assert response.status_code == 200, response.text
    finally:
        await server.stop()

    assert managed.managed_memory_http.status() == {"running": False}
    with pytest.raises(ValueError, match="service is not running"):
        plugin.resolve_memory_plugin_options(host, {}, {"mode": "http"})


@pytest.mark.asyncio
async def test_enterprise_does_not_start_a_shared_personal_memory_service(tmp_path, monkeypatch):
    from jiuwenswarm.enterprise.tenant.memory import seed_tenant_memory_plugin

    start = AsyncMock()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setattr(plugin, "get_config", lambda: {})
    monkeypatch.delenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", raising=False)
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    tenant = build_tenant_key("group", "bot", "user")
    await seed_tenant_memory_plugin(tenant)
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        assert not plugin.memory_plugin_builtin_seeded()
        assert not managed.bundled_memory_available({})
        assert not plugin.memory_plugin_default_enabled()
    monkeypatch.setattr(managed.managed_memory_http, "start", start)

    managed.start_bundled_memory_http()

    start.assert_not_called()
    with pytest.raises(ValueError, match="multi-tenant"):
        plugin.resolve_memory_plugin_options({}, {}, {})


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
    options = plugin.resolve_memory_plugin_options(
        host, {}, {"api_key": "wrong", "base_url": "http://other", "trusted_headers": {"X-Org-Id": "other"}},
        session_id="work-a",
    )
    assert options["base_url"] == "https://memory.example.test"
    assert options["api_key"] == "personal-key"
    assert options["user_id"] == options["identity_user"] == "alice"
    assert "trusted_headers" not in options and "session_id" not in options
    connection, _ = jiuwen_rail_builder.memory_connection_options({"memory": {"builtin": {"jiuwen": options}}})
    assert connection["api_key"] == "personal-key" and "trusted_headers" not in connection
    monkeypatch.delenv("JIUWEN_MEMORY_API_KEY")
    assert not managed.bundled_memory_available(host)
    assert not plugin.memory_plugin_default_enabled()
    with pytest.raises(plugin.ExternalMemoryUnavailable):
        plugin.resolve_memory_plugin_options(host, {}, {"api_key": "wrong"})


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


@pytest.mark.parametrize("profile,shared", [("work", True), ("team", True), ("code", False), ("other", False)])
def test_enterprise_memory_session_by_profile(tmp_path, monkeypatch, profile: str, shared: bool):
    from runpy import run_path

    from jiuwenswarm.extensions.sdk.plugin_runtime import PluginRuntimeServices

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "deployment-key")
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    tenant = build_tenant_key("group", "bot", "user")
    host = SimpleNamespace(team_binding={"team": "team-one"}, team_enabled=lambda: True)
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        plugin.ensure_memory_plugin_installed()
        package = packages.resolve_plugin_runtime_dir(plugin.MEMORY_PLUGIN_ID)
        factory = run_path(str(package / "rails/memory_rail.py"))["MemoryRailFactory"]
        for session_id in ("chat-a", "chat-b"):
            runtime = PluginRuntimeServices(
                plugin_id=plugin.MEMORY_PLUGIN_ID, session_id=session_id, member_card_id="main",
                profile=profile, services={"memory_context": host},
            )
            options = factory.prepare_plugin_context(runtime)
            config = {"memory": {"builtin": {"jiuwen": options}}}
            assert jiuwen_rail_builder.get_jiuwen_memory_scope(config) == {
                "org": "group", "space": "bot", "user": "user", "agent": "main_agent",
                "session": "" if shared else session_id,
            }


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["agent.work.normal", "agent.code.normal"])
async def test_enterprise_plugin_uses_native_scope_across_sessions(tmp_path, monkeypatch, mode):
    from jiuwenswarm.enterprise.tenant.memory import seed_tenant_memory_plugin
    from jiuwenswarm.enterprise.tenant.tenant_agent_pool import TenantAgentPool

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "deployment-key")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137/")
    monkeypatch.setattr(plugin, "get_config", lambda: {})
    tenant = build_tenant_key("group", "bot", "user")
    params = {"mode": mode}
    pool = TenantAgentPool()
    try:
        await pool.get_agent_manager(tenant)
        with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
            assert managed.bundled_memory_available({})
            assert plugin.default_memory_plugins("session-a", params, []) == [plugin.MEMORY_PLUGIN_ID]
            assert plugin.default_memory_plugins("session-b", params, []) == [plugin.MEMORY_PLUGIN_ID]
            save_session_equipment("session-b", plugin_names=[])
            assert plugin.default_memory_plugins("session-b", params, []) == []
            options = plugin.resolve_memory_plugin_options(
                {"memory": {"builtin": {"jiuwen": {"connection": "local", "session_id": "session-a"}}}},
                {"identity_user": "developer"}, {"base_url": "http://other", "api_key": "wrong"},
                session_id="session-b",
            )
            assert options == {
                "mode": "http", "base_url": "http://cluster-memory:8137", "space": "bot",
                "scope_id": "group", "identity_org": "group", "agent_id": "main_agent",
                "user_id": "user", "identity_user": "user", "session_id": "session-b",
            }
            packages.uninstall_plugin_package({"id": plugin.MEMORY_PLUGIN_ID})
            await seed_tenant_memory_plugin(tenant)
            assert plugin.default_memory_plugins("session-c", params, []) == []
    finally:
        await pool.cleanup()


@pytest.mark.asyncio
async def test_enterprise_work_cluster_uses_only_the_current_tenant_plugin(tmp_path, monkeypatch):
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _HttpClient
    from openjiuwen.harness.rails import JiuwenTeamMemoryRail

    from jiuwenswarm.agents.swarm.providers import team_memory

    async def discover_index(client):
        client.collective_index = True
        client.collective_document = False

    monkeypatch.setattr(_HttpClient, "initialize", discover_index)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "deployment-key")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    config = {"memory": {"builtin": {"provider": "legacy", "jiuwen": {"connection": "local"}}}}
    monkeypatch.setattr(plugin, "get_config", lambda: config)
    monkeypatch.setattr(team_memory_members, "_prepare_members", AsyncMock(return_value=True))
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None)
    tenant = build_tenant_key("group", "bot", "user")
    mode = "team.work.normal"
    session = "cluster-work"
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        plugin.ensure_memory_plugin_installed()
        assert plugin.memory_plugin_selected_by_default({"mode": mode})
        assert not plugin.memory_plugin_selected_by_default({"mode": "team.code.normal"})
        ctx = SwarmBuildContext(
            session_id=session, mode=mode, config=config, member_name="leader", role="leader",
            memory_team="user:team", memory_project="user:default",
        )
        assert team_memory._team_identity(ctx)[1]["ordinary_project"] == "default"
        assert "ordinary_project" not in team_memory._team_identity(replace(ctx, role="teammate"))[1]
        seed = {}
        assert await prepare_team_memory(ctx, seed=seed)
        call = team_memory_members._prepare_members.await_args
        settings = call.args[0]["memory"]["builtin"]["jiuwen"]
        assert settings["mode"] == "http" and "api_key" not in settings and settings["space"] == "bot"
        assert "session_id" not in settings
        assert (settings["identity_org"], settings["identity_user"], settings["agent_id"]) == (
            "group", "user", "main_agent",
        )
        assert call.args[1:] == ({"project": ctx.memory_project, "team": ctx.memory_team}, ("main_agent",))
        assert not call.kwargs["managed_only"]
        _, mount = team_memory.build_team_memory({}, ctx)
        model = Model(model_client_config=ModelClientConfig(
            client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1",
        ), model_config=ModelRequestConfig(model="cluster-work"))
        agent = create_deep_agent(
            model=model, workspace=str(tmp_path), auto_create_workspace=False, enable_task_loop=False,
            add_general_purpose_agent=False, enable_read_image_multimodal=False,
        )
        turn = SimpleNamespace(agent=agent, inputs=SimpleNamespace(), extra={})
        monkeypatch.setattr(JiuwenTeamMemoryRail, "before_invoke", AsyncMock())
        await mount.before_invoke(turn)
        rail = mount._rail
        assert isinstance(rail, JiuwenTeamMemoryRail)
        assert agent.ability_manager.get("team_memory_search") is not None
        assert agent.ability_manager.get("team_memory_write") is not None
        assert agent.ability_manager.get("team_memory_read") is None
        schema = next(item for item in rail._provider.get_tool_schemas() if item["name"] == "team_memory_write")
        assert "personal_daily" in schema["parameters"]["properties"]["kind"]["enum"]
        assert agent.ability_manager.get("agent_memory_conclude") is None
        await mount.before_invoke(turn)
        assert mount._rail is rail
        monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://new-memory:8137")
        await mount.before_invoke(turn)
        assert mount._rail is not None and mount._rail is not rail
        assert not rail.attached_agents
        monkeypatch.delenv("JIUWEN_MEMORY_BASE_URL")
        await mount.before_invoke(turn)
        assert mount._rail is None and agent.ability_manager.get("team_memory_search") is None
        assert not await prepare_team_memory(ctx, seed=seed)
        assert team_memory.build_team_memory({}, ctx) is None
        monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
        plugin.persist_team_memory_selection(session, {"mode": mode, "plugin_names": []})
        await mount.before_invoke(turn)
        assert mount._rail is None


def test_enterprise_memory_requires_gateway_key_and_bound_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "deployment-key")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    tenant = build_tenant_key("group", "bot", "user")
    for bot, user in [("bot", "default"), ("", "user"), ("bot", ""), ("bot", "us\ner")]:
        with TenantContext.scoped(tenant, group_id="group", bot_id=bot, user_id=user):
            assert not managed.bundled_memory_available({})
            with pytest.raises(plugin.ExternalMemoryUnavailable):
                plugin.resolve_memory_plugin_options({}, {}, {"api_key": "override"})
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        settings = plugin.resolve_memory_plugin_options({}, {}, {"api_key": "override"})
        assert "api_key" not in settings
        config = {"memory": {"builtin": {"jiuwen": settings}}}
        options, _ = jiuwen_rail_builder.memory_connection_options(config)
        assert options["api_key"] == "deployment-key"
        assert options["trusted_headers"] == {
            "X-Org-Id": "group", "X-Space-Id": "bot",
            "X-Principal-Id": "user", "X-Principal-Type": "user",
        }
        monkeypatch.delenv("JIUWEN_MEMORY_API_KEY")
        assert not managed.bundled_memory_available({})
        with pytest.raises(plugin.ExternalMemoryUnavailable):
            plugin.resolve_memory_plugin_options({}, {}, {"api_key": "override"})
        monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "deployment-key")
        monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://user:secret@cluster-memory")
        assert not managed.bundled_memory_available({})


@pytest.mark.asyncio
async def test_enterprise_chat_continues_if_endpoint_disappears_after_preflight(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "deployment-key")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    tenant = build_tenant_key("group", "bot", "user")
    available = managed.bundled_memory_available

    def revoke_after_check(config):
        assert available(config)
        monkeypatch.delenv("JIUWEN_MEMORY_BASE_URL")
        return True

    monkeypatch.setattr(managed, "bundled_memory_available", revoke_after_check)
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        plugin.ensure_memory_plugin_installed()
        adapter = interface_deep.JiuWenSwarmDeepAdapter()
        adapter._instance = SimpleNamespace(card=SimpleNamespace(id="main"))
        adapter._config_base_cache = {"plugins": {}}
        response = await adapter._ensure_chat_extensions(SimpleNamespace(
            params={"mode": "agent.work.normal", "plugin_names": [plugin.MEMORY_PLUGIN_ID]},
            session_id="revoked", request_id="first-turn", channel_id="web", metadata={},
        ))
        assert response is None, getattr(response, "payload", None)
        assert not available({})
        assert plugin.MEMORY_PLUGIN_ID not in adapter.get_plugin_runtime_manager().bindings
        assert get_session_equipment("revoked")["plugin_names"] == [plugin.MEMORY_PLUGIN_ID]


@pytest.mark.asyncio
async def test_enterprise_http_memory_survives_client_replacement_and_isolates_users(tmp_path, monkeypatch):
    from dataclasses import replace

    from jiuwen_memory.api import Scope, register_trusted_principal
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _agent_default_config
    from jiuwen_memory_entry.http_server.__main__ import HttpServer, load_config

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "deployment-key")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))

    sdk = _agent_default_config()
    sdk["globals"].update(embedder_dim=64, watch_document=False)
    sdk["markdown_store"]["default"]["params"]["root"] = str(tmp_path / "store")
    sdk["embedder"]["default"] = "hashing"
    sdk["extractor"]["default"] = "keyword"
    sdk["llm"]["default"] = "echo"
    sdk["security"] = {"default": {"target": "standard", "params": {
        "authenticator": {"target": "trusted", "params": {"gateway_key": "deployment-key"}},
    }}}
    service = HttpServer.build(load_config([{"memory_api": sdk}]))
    for user in ("alice", "bob"):
        register_trusted_principal(service.authenticator, Scope(org="org", user=user))
    authenticate = service.authenticator.authenticate

    def scoped_user(credentials):
        assert credentials.api_key == "deployment-key"
        auth = authenticate(credentials)
        return replace(auth, actor=replace(auth.actor, space=credentials.headers["x-space-id"]))

    monkeypatch.setattr(service.authenticator, "authenticate", scoped_user)

    @asynccontextmanager
    async def client(user, session):
        tenant = build_tenant_key("org", "bot", user)
        with TenantContext.scoped(tenant, group_id="org", bot_id="bot", user_id=user):
            options = plugin.resolve_memory_plugin_options({}, {}, {})
            provider = jiuwen_rail_builder.build_jiuwen_memory_provider(
                {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": options}}},
            )
            try:
                await provider.initialize(scope_id="org", user_id=user, session_id=session)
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
        (tmp_path / "logs" / "logs", core_logs),
    )
    for alias, target in aliases:
        _winapi.CreateJunction(str(target), str(alias))
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    monkeypatch.setattr(paths, "_legacy_migration_done", False)

    paths._do_migrate_profile_data_root_layout()

    assert checkpoint.read_bytes() == b"checkpoint"
    assert runtime_log.read_bytes() == b"runtime log"
    for alias, target in aliases:
        assert alias.samefile(target)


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
