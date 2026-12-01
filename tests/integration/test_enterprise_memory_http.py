# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bundled Work memory with the released HTTP service and ordinary USER keys."""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import Any

import pytest
from jiuwen_memory.api import Scope
from jiuwen_memory.common.security.authentication.key_store import fingerprint
from jiuwen_memory.common.security.types import Role
from jiuwen_memory_entry.core.profiles import OFFLINE, load_config
from jiuwen_memory_entry.http_server.__main__ import HttpServer

from jiuwenswarm.agents.harness.common.memory.plugin import MEMORY_PLUGIN_ID, host_memory_context
from jiuwenswarm.enterprise.memory_request_auth import bind_memory_key
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key
from jiuwenswarm.extensions.sdk.plugin_runtime import PluginRuntimeServices


@dataclass
class MemoryService:
    url: str
    tokens: dict[str, str] = field(repr=False)
    key_store: Any = field(repr=False)
    responses: list[tuple[str, int]]


@pytest.fixture
def memory_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryService]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "swarm"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    security = {"default": {"target": "standard", "params": {"authenticator": {"target": "api_key"}}}}
    service = HttpServer.build(load_config([OFFLINE, {"memory_api": {"security": security}}]))
    responses = []

    class ObservedHandler(service.handler_cls()):
        def send_response(self, code: int, message: str | None = None) -> None:
            responses.append((self.path, code))
            super().send_response(code, message)

    try:
        keys = service.authenticator.key_store
        tokens = {user: keys.issue(Scope(org="org", user=user), Role.USER) for user in ("alice", "bob")}
        with ThreadingHTTPServer(("127.0.0.1", 0), ObservedHandler) as listener:
            thread = Thread(target=listener.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{listener.server_port}"
                config = {"memory": {"plugin": {"remote_url": url}}}
                monkeypatch.setattr("jiuwenswarm.agents.harness.common.memory.plugin.get_config", lambda: config)
                yield MemoryService(url, tokens, keys, responses)
            finally:
                listener.shutdown()
                thread.join()
    finally:
        service.close(wait=True)


@contextmanager
def user_request(user: str, token: str | None) -> Iterator[None]:
    with TenantContext.scoped(
        build_tenant_key("org", "bot", user), group_id="org", bot_id="bot", user_id=user,
    ), bind_memory_key(token):
        yield


@asynccontextmanager
async def work_memory(url: str, session_id: str) -> AsyncIterator[Any]:
    factory = import_module(
        "jiuwenswarm.resources.agent.workspace.plugins.plugin_packages.agent-memory-plugin.rails.memory_rail",
    ).MemoryRailFactory
    config = {"memory": {"plugin": {"remote_url": url}, "builtin": {"provider": "jiuwen"}}}
    context = host_memory_context(config, agent_name="main_agent", project_dir=None, sdk_media_globals=lambda _: {})
    runtime = PluginRuntimeServices(
        plugin_id=MEMORY_PLUGIN_ID, session_id=session_id, member_card_id="work", profile="work",
        services={"memory_context": context}, host_config=config,
    )
    runtime = runtime.with_options(factory.prepare_plugin_context(runtime))
    rail = factory.from_plugin_context(params={}, context=SimpleNamespace(extras={"plugin_runtime": runtime}))
    try:
        await rail.before_invoke(SimpleNamespace(inputs=SimpleNamespace(query=""), session=None, extra={}))
        yield rail._provider
    finally:
        await rail.aclose()


async def conclude(provider: Any, marker: str) -> dict:
    return json.loads(await provider.handle_tool_call("agent_memory_conclude", {"conclusion": marker}))


async def search(provider: Any, query: str) -> list[str]:
    result = json.loads(await provider.handle_tool_call("agent_memory_search", {"query": query}))
    assert "error" not in result, result
    return [item["memory"] for item in result.get("results", [])]


@pytest.mark.asyncio
async def test_concurrent_users_recall_only_their_own_memory_in_new_sessions(memory_service: MemoryService) -> None:
    markers = {"alice": "Alice prefers the cobalt observatory.", "bob": "Bob prefers the amber sailboat."}

    async def write(user: str) -> None:
        with user_request(user, memory_service.tokens[user]):
            async with work_memory(memory_service.url, f"{user}-first") as provider:
                assert (await conclude(provider, markers[user])).get("item_id")

    async def recall(user: str, other: str) -> None:
        with user_request(user, memory_service.tokens[user]):
            async with work_memory(memory_service.url, f"{user}-second") as provider:
                assert markers[user] in await search(provider, markers[user])
                assert markers[other] not in await search(provider, markers[other])

    await asyncio.gather(write("alice"), write("bob"))
    await asyncio.gather(recall("alice", "bob"), recall("bob", "alice"))


@pytest.mark.asyncio
async def test_revoking_a_user_key_denies_existing_client_and_keeps_other_user_working(
    memory_service: MemoryService,
) -> None:
    marker = "Alice prefers a violet kite."
    with user_request("alice", memory_service.tokens["alice"]):
        async with work_memory(memory_service.url, "alice") as provider:
            assert (await conclude(provider, marker)).get("item_id")
            assert marker in await search(provider, marker)
            memory_service.key_store.revoke(fingerprint(memory_service.tokens["alice"]))
            denied_write = await conclude(provider, "A revoked write must fail.")
            denied_search = json.loads(await provider.handle_tool_call("agent_memory_search", {"query": marker}))
            for denied in (denied_write, denied_search):
                assert denied.get("error") and denied.get("success") is False
                assert marker not in json.dumps(denied)
                assert memory_service.tokens["alice"] not in json.dumps(denied)
            assert memory_service.responses[-2:] == [("/v1/add", 401), ("/v1/search", 401)]
    with user_request("bob", memory_service.tokens["bob"]):
        async with work_memory(memory_service.url, "bob") as provider:
            bob_marker = "Bob prefers a garnet lantern."
            assert (await conclude(provider, bob_marker)).get("item_id")
            assert bob_marker in await search(provider, bob_marker)


@pytest.mark.asyncio
async def test_missing_user_credential_cannot_reuse_an_initialized_work_rail(
    memory_service: MemoryService,
) -> None:
    marker = "Alice prefers a striped umbrella."
    with user_request("alice", memory_service.tokens["alice"]):
        async with work_memory(memory_service.url, "same-session") as provider:
            assert (await conclude(provider, marker)).get("item_id")
            assert marker in await search(provider, marker)
            before = list(memory_service.responses)
            with user_request("alice", None):
                denied_write = await conclude(provider, "missing credential")
                denied_search = json.loads(await provider.handle_tool_call("agent_memory_search", {"query": marker}))
                for denied in (denied_write, denied_search):
                    assert denied.get("error") and denied.get("success") is False
                    assert marker not in json.dumps(denied)
                with pytest.raises(ValueError):
                    async with work_memory(memory_service.url, "fresh-session"):
                        pytest.fail("The Work plugin mounted without its user credential")
            assert memory_service.responses == before


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_enterprise_plane")
async def test_rest_work_chat_recalls_the_callers_memory_in_a_new_session(
    memory_service: MemoryService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging

    import httpx
    from agent_gateway.extensions.registry import ExtensionRegistry
    from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig, ToolCall
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.runner.callback.framework import AsyncCallbackFramework
    from openjiuwen.harness import create_deep_agent

    from jiuwenswarm.agents.harness.common.memory import plugin
    from jiuwenswarm.runtime.events import RuntimeEvent
    from jiuwenswarm.server.agent_http_routes import build_http_app
    from jiuwenswarm.server.app_services import AppServices
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    config = {
        "react": {}, "modes": {"agent": {"memory": {"enabled": True}}},
        "memory": {"mode": "local", "engine": "builtin", "plugin": {"remote_url": memory_service.url},
                   "builtin": {"provider": "jiuwen", "jiuwen": {
                       "mode": "sdk", "base_url": "http://127.0.0.1:1",
                   }}},
    }
    registry = ExtensionRegistry(callback_framework=AsyncCallbackFramework(), config={}, logger=logging.getLogger(__name__))
    monkeypatch.setattr(ExtensionRegistry, "_instance", registry)
    monkeypatch.setattr(plugin, "get_config", lambda: config)
    monkeypatch.setattr(interface_deep, "get_config", lambda: config)
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None)

    async def chat_model(self, messages, **kwargs):
        last = messages[-1]
        if last.role == "tool":
            return AssistantMessage(content=str(last.content))
        if last.content == "What mineral do I prefer?":
            return AssistantMessage(content="", tool_calls=[ToolCall(
                id="find-favorite", type="function", name="agent_memory_search",
                arguments=json.dumps({"query": "favorite mineral"}),
            )])
        return AssistantMessage(content="Acknowledged.")

    monkeypatch.setattr(Model, "invoke", chat_model)
    model = Model(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1"),
        model_config=ModelRequestConfig(model="deterministic-work-chat"),
    )

    async def run_work(request, **kwargs):
        # Replace the deployment's worker pool; the Work equipment transition and Agent both run normally.
        project = tmp_path / "project"
        project.mkdir(exist_ok=True)
        adapter = interface_deep.JiuWenSwarmDeepAdapter()
        adapter._parent_session_id = request.session_id
        adapter._project_dir = adapter._workspace_dir = adapter._agent_workspace_dir = str(project)
        adapter._config_base_cache, adapter._config_cache = config, config["react"]
        adapter._model, adapter._default_model_name = model, "deterministic-work-chat"
        adapter._instance = create_deep_agent(
            model=model, workspace=str(project), auto_create_workspace=False,
            enable_task_loop=False, add_general_purpose_agent=False, enable_read_image_multimodal=False,
        )
        try:
            plugin.ensure_memory_plugin_installed()
            await adapter._instance.ensure_initialized()
            await adapter._handle_memory_rail_by_config("agent")
            assert adapter._memory_rail is None
            selected = await adapter._ensure_chat_extensions(request)
            assert selected is None, getattr(selected, "payload", None)
            binding = adapter.get_plugin_runtime_manager().bindings[MEMORY_PLUGIN_ID]
            assert binding.runtime.resources and adapter._instance.ability_manager.get("agent_memory_search")
            assert adapter._instance.ability_manager.get("agent_memory_read_md_file") is None
            assert adapter._instance.ability_manager.get("agent_memory_edit_md_file") is None
            output = await adapter._instance.invoke({"query": request.params["query"], "conversation_id": request.session_id})
            return [RuntimeEvent(request.request_id, request.channel_id, request.session_id,
                                 {"event_type": "chat.final", "content": output["output"]}, is_complete=True)]
        finally:
            await adapter.get_plugin_runtime_manager().close()

    services = AppServices()
    services.runtime = SimpleNamespace(agent_manager=None, invoke=run_work,
                                       begin_chat_request=lambda *_: None, end_chat_request=lambda *_: None)
    transport = httpx.ASGITransport(app=build_http_app(services))
    markers = {"alice": "amethyst", "bob": "jasper"}

    async def chat(client, user, session, query):
        response = await client.post(
            "/api/v1/chat/completions",
            headers={"X-Group-Id": "org", "X-Bot-Id": "bot", "X-User-Id": user, "X-Session-Id": session,
                     "X-Memory-Token": memory_service.tokens[user]},
            json={"query": query, "mode": "agent", "plugin_names": [MEMORY_PLUGIN_ID]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["ok"], response.text
        return response.json()["data"]["content"]

    await Runner.start()
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://work.test") as client:
            for user, marker in markers.items():
                await chat(client, user, f"{user}-write", f"My favorite mineral is {marker}.")
            for user, other in (("alice", "bob"), ("bob", "alice")):
                answer = await chat(client, user, f"{user}-recall", "What mineral do I prefer?")
                assert markers[user] in answer
                assert markers[other] not in answer
            assert all("md_file" not in path for path, _ in memory_service.responses)
    finally:
        await Runner.stop()
