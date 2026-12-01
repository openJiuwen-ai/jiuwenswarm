# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Work and Code session-owned memory, using a deterministic model and HTTP responses."""

import asyncio
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openjiuwen.core.foundation.llm import (
    AssistantMessage,
    Model,
    ModelClientConfig,
    ModelRequestConfig,
)
from openjiuwen.core.runner import Runner
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.memory import plugin
from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    memory_project_key,
)
from jiuwenswarm.common import utils as paths
from jiuwenswarm.server.runtime import managed_memory_http as managed
from jiuwenswarm.server.runtime.agent_adapter import interface_code, interface_deep


@pytest.fixture
def offline_sdk():
    return {
        "llm": {"default": "echo"},
        "extractor": {"default": {"target": "keyword", "params": {"chunker": "default"}}},
        "embedder": {"default": "hashing"},
        "globals": {"embedder_dim": 64},
    }


@pytest.fixture
def memory_service():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            replies = {
                "/v1/search": {"items": [{"unit_id": "test-unit", "content": "violet-otter-713", "tier": "semantic"}]},
                "/v1/add": {"units": [{"id": "saved-turn"}]},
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


def _agent_session(adapter_type, session_id, project_dir, config):
    model = Model(model_client_config=ModelClientConfig(
        client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1",
    ), model_config=ModelRequestConfig(model="memory-plugin-test"))
    adapter = adapter_type()
    project_dir.mkdir(parents=True, exist_ok=True)
    adapter._parent_session_id = session_id
    adapter._agent_workspace_dir = str(project_dir)
    adapter._workspace_dir = str(project_dir)
    adapter._project_dir = str(project_dir)
    adapter._startup_config_base = config
    adapter._config_base_cache = config
    adapter._config_cache = config["react"]
    adapter._model, adapter._default_model_name = model, "memory-plugin-test"
    adapter._instance = create_deep_agent(
        model=model, workspace=str(project_dir), auto_create_workspace=False,
        enable_task_loop=False, add_general_purpose_agent=False, enable_read_image_multimodal=False,
    )
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,adapter_type", [
    ("agent", interface_deep.JiuWenSwarmDeepAdapter),
    ("code", interface_code.JiuwenSwarmCodeAdapter),
])
async def test_bundled_plugin_recall_writeback_and_explicit_disable(
    mode, adapter_type, tmp_path, monkeypatch, memory_service,
):
    for key in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.setenv(key, "" if key.upper() == "NO_PROXY" else "http://127.0.0.1:1")
    url, requests = memory_service
    marker = "violet-otter-713"
    connection = {"base_url": url, "api_key": "test-key", "identity_org": "local", "identity_user": "developer"}
    monkeypatch.setattr(managed, "start_bundled_memory_http", lambda config: connection.copy())
    # The singleton can rotate after start returns. Never fetch another session's token.
    monkeypatch.setattr(managed.managed_memory_http, "connection_options",
                        lambda: pytest.fail("the plugin reread global listener credentials"))
    options = {"mode": "http"}
    config = {
        "react": {},
        "modes": {"agent": {"memory": {"enabled": True}}, "code": {"memory": {"enabled": True}}},
        "memory": {"builtin": {"provider": "jiuwen", "jiuwen": options}},
    }
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    for module in (interface_deep, interface_code):
        monkeypatch.setattr(module, "get_config", lambda: config)
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None, raising=False)
    seen_messages = []

    async def fake_model(self, messages, **kwargs):
        seen_messages.append("\n".join(str(message.content) for message in messages))
        return AssistantMessage(content="A deterministic reply.")

    monkeypatch.setattr(Model, "invoke", fake_model)
    session_id = f"memory-test-{mode}"
    project_dir = tmp_path / "workspace"
    adapter = _agent_session(adapter_type, session_id, project_dir, config)

    async def reconcile():
        if mode == "code":
            await adapter._update_rails_for_mode(mode)
        else:
            await adapter._handle_memory_rail_by_config(mode)
            await adapter._handle_external_memory_rail_by_config()
        return adapter._jiuwen_memory_rail

    await Runner.start()
    try:
        await adapter._instance.ensure_initialized()
        # Simulate a running session with stock memory already mounted before enable.
        class PriorStockRail(DeepAgentRail):
            pass

        prior = PriorStockRail()
        await adapter._instance.register_rail(prior)
        setattr(adapter, "_coding_memory_rail" if mode == "code" else "_memory_rail", prior)
        rail = await reconcile()
        assert adapter._instance.find_rail_by_name("PriorStockRail") is None
        assert await reconcile() is rail
        assert rail is not None, "plugin rail should mount against a live managed HTTP endpoint"
        assert adapter._instance.find_rail_by_name(type(rail).__name__) is rail
        tool = "agent_memory_search"
        assert adapter._instance.ability_manager.get(tool) is not None

        query = "What should we remember?"
        await adapter._instance.invoke({"query": query, "conversation_id": session_id})
        assert marker in seen_messages[-1]
        expected_scope = {"org": "local", "space": "", "user": "developer",
                          "agent": "main_agent", "session": "__default__"}
        searches = [body for path, body in requests if path == "/v1/search"]
        assert searches and all(body["context"]["scope"] == expected_scope for body in searches)

        # 显式关闭：provider 置空回到 stock 路径，插件 rail 卸载、不再召回/回写
        disabled_config = json.loads(json.dumps(config))
        disabled_config["memory"]["builtin"]["provider"] = ""
        for module in (interface_deep, interface_code):
            monkeypatch.setattr(module, "get_config", lambda: disabled_config)
        adapter._startup_config_base = disabled_config
        adapter._config_base_cache = disabled_config
        assert await reconcile() is None
        assert adapter._instance.find_rail_by_name(type(rail).__name__) is None
        assert adapter._instance.ability_manager.get(tool) is None

        previous_request_count = len(requests)
        await adapter._instance.invoke({"query": "New turn after disabling memory", "conversation_id": session_id})
        await asyncio.sleep(0)
        # 关闭后：不再发记忆请求（不召回也不回写）。历史轮次里已渲染的
        # memory-context 段会随会话历史回放，不计入；只要求本轮没有新注入
        # （marker 不再出现在新消息尾部）。
        assert len(requests) == previous_request_count
        last_turn = seen_messages[-1].split("New turn after disabling memory", 1)[-1]
        assert marker not in last_turn
        # 回写（sync_turn → /v1/add）是 Work 场景 rail 的行为；Code 场景的
        # 编码记忆 rail 只做召回注入，写路径走 md 工具（确定性模型不调用）。
        writes = [body for path, body in requests if path == "/v1/add"]
        if mode == "agent":
            assert len(writes) == 1
            assert query in json.dumps(writes[0])
            assert writes[0]["scope"] == expected_scope
            assert writes[0]["system_metadata"]["project"] == memory_project_key(project_dir)
        else:
            assert not writes
    finally:
        if adapter._jiuwen_memory_rail is not None:
            await adapter._close_jiuwen_memory_rail()
        await Runner.stop()


def test_managed_listener_rejects_echo_extraction(tmp_path, monkeypatch):
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    with pytest.raises(ValueError):
        manager.start({}, {"sdk": {"llm": {"default": "echo"}}})
    assert manager.status() == {"running": False}


def test_managed_http_requires_key_and_stops(tmp_path, monkeypatch, offline_sdk):
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    options = {"sdk": offline_sdk}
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
async def test_managed_listener_starts_and_stops_from_host_config(tmp_path, monkeypatch, offline_sdk):
    """Start/stop the selected listener through the host configuration entry point."""
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    host = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "sdk",
        "identity_user": "local-tester",
        "sdk": offline_sdk,
    }}}}
    monkeypatch.setattr(managed, "get_config", lambda: host)
    options = plugin.memory_http_server_options(host, {}, host["memory"]["builtin"]["jiuwen"])
    assert "sdk" in options

    await asyncio.to_thread(managed.start_bundled_memory_http)
    try:
        assert managed.managed_memory_http.status()["running"] is True
        connection = managed.managed_memory_http.connection_options()
        url = connection["base_url"]
        assert url.startswith("http://127.0.0.1:")
        body = {"scope": {"org": "local", "user": "local-tester"}, "limit": 1}
        with httpx.Client(trust_env=False, timeout=5) as client:
            response = await asyncio.to_thread(
                client.post, f"{url}/v1/list",
                headers={"Authorization": f"Bearer {connection['api_key']}"}, json=body,
            )
        assert response.status_code == 200, response.text
    finally:
        await asyncio.to_thread(managed.managed_memory_http.stop)
    assert managed.managed_memory_http.status() == {"running": False}


def test_enterprise_does_not_start_a_shared_personal_memory_service(monkeypatch):
    from unittest.mock import AsyncMock

    start = AsyncMock()
    monkeypatch.setattr(managed, "is_enterprise", lambda: True)
    monkeypatch.setattr(plugin, "is_enterprise", lambda: True)
    monkeypatch.setattr(managed.managed_memory_http, "start", start)

    managed.start_bundled_memory_http()

    start.assert_not_called()
    with pytest.raises(ValueError, match="multi-tenant"):
        plugin.resolve_memory_plugin_options({}, {}, {}, connection={})


@pytest.mark.asyncio
async def test_listener_rotation_rebinds_even_if_the_port_is_reused(monkeypatch):
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(register_rail=AsyncMock(), unregister_rail=AsyncMock())
    config = {
        "modes": {"agent": {"memory": {"enabled": True}}},
        "memory": {"builtin": {"provider": "jiuwen"}},
    }
    adapter._startup_config_base = config
    adapter._project_dir = None
    adapter._workspace_dir = "/temporary/session-working-directory"
    current = {"base_url": "http://127.0.0.1:1", "identity_org": "local", "identity_user": "alice", "api_key": "a"}
    monkeypatch.setattr(managed, "start_bundled_memory_http", lambda config: current.copy())
    monkeypatch.setattr(managed.managed_memory_http, "connection_options",
                        lambda: pytest.fail("unexpected global lookup during mount"))
    # Exercise the real prepare/from factory to verify that it receives the same identity as start.
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder

    bound = []
    def capture(config, *, options, **kwargs):
        bound.append((options["identity_user"], options["api_key"], kwargs["project"]))
        return SimpleNamespace(aclose=AsyncMock())

    monkeypatch.setattr(jiuwen_rail_builder, "build_jiuwen_memory_rail", capture)
    await adapter._handle_memory_rail_by_config("agent")
    first = adapter._jiuwen_memory_rail
    current.update(api_key="b", identity_user="bob")
    await adapter._handle_memory_rail_by_config("agent")
    assert bound == [("alice", "a", "default"), ("bob", "b", "default")]
    assert adapter._jiuwen_memory_rail is not first
    first.aclose.assert_awaited_once()
    await adapter._close_jiuwen_memory_rail()


def test_supported_memory_session_gates_team_modes():
    assert plugin.supported_memory_session({"mode": "agent"}) is True
    assert plugin.supported_memory_session({"mode": "code"}) is True
    assert plugin.supported_memory_session({"mode": "code.normal"}) is True
    assert plugin.supported_memory_session({"mode": "team"}) is False
    assert plugin.supported_memory_session({"mode": "agent", "team": "t1"}) is False
    assert plugin.supported_memory_session({"mode": ""}) is False


def test_memory_session_gate_requires_request_params_to_be_an_object():
    from jiuwenswarm.server.wire_parse import parse_inbound

    invalid = parse_inbound('{"request_id":"bad-params","params":["not","an","object"]}').request
    assert invalid is not None
    assert not plugin.supported_memory_session(invalid.params, default_mode="agent")
    assert plugin.supported_memory_session({}, default_mode="agent")
    assert not plugin.supported_memory_session({"mode": ""}, default_mode="agent")


@pytest.mark.parametrize("mode", ["agent", "code"])
def test_plugin_ownership_uses_the_same_policy_for_hooks_and_mount(mode, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface import _plugin_owns_memory
    from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
        JiuwenSwarmFlashAdapter,
    )

    adapter_cls = interface_code.JiuwenSwarmCodeAdapter if mode == "code" else interface_deep.JiuWenSwarmDeepAdapter
    adapter = adapter_cls()
    config = {
        "memory": {"builtin": {"provider": "jiuwen"}},
        "modes": {mode: {"memory": {"enabled": True}}},
    }
    adapter._startup_config_base = config
    assert adapter.bundled_memory_owns_turn()
    assert _plugin_owns_memory(adapter, {"mode": mode})
    assert not _plugin_owns_memory(adapter, ["invalid"])
    assert not _plugin_owns_memory(adapter, [])
    assert not _plugin_owns_memory(adapter, {"mode": mode, "team": "members"})
    assert not _plugin_owns_memory(adapter, {"mode": mode, "eternal_conversation_enabled": "true"})
    adapter._session_instance_sub_mode = "team"
    assert not adapter.bundled_memory_owns_turn()
    adapter._session_instance_sub_mode = None
    for engine in ("none", "external"):
        config["memory"]["engine"] = engine
        assert not adapter.bundled_memory_owns_turn()
    config["memory"]["engine"] = "builtin"
    config["memory"]["plugin"] = {"default_enabled": False}
    assert not adapter.bundled_memory_owns_turn()
    config["memory"]["plugin"]["default_enabled"] = True
    config["modes"][mode]["memory"]["enabled"] = False
    assert not adapter.bundled_memory_owns_turn()
    config["modes"][mode]["memory"]["enabled"] = True
    flash = JiuwenSwarmFlashAdapter()
    flash._startup_config_base = config
    assert not _plugin_owns_memory(flash, {"mode": "agent"})
    monkeypatch.setattr(plugin, "is_enterprise", lambda: True)
    assert not _plugin_owns_memory(adapter, {"mode": mode})


@pytest.mark.asyncio
async def test_failed_unregistration_is_retried_before_mounting_stock():
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter._startup_config_base = {"memory": {"builtin": {"provider": ""}}}
    old = SimpleNamespace(aclose=AsyncMock())
    adapter._jiuwen_memory_rail = old
    adapter._instance = SimpleNamespace(unregister_rail=AsyncMock(side_effect=[RuntimeError("busy"), None]))
    await adapter._handle_memory_rail_by_config("agent")
    assert adapter._jiuwen_memory_rail is old
    await adapter._handle_memory_rail_by_config("agent")
    assert adapter._jiuwen_memory_rail is None
    assert adapter._instance.unregister_rail.await_count == 2


@pytest.mark.asyncio
@pytest.mark.usefixtures("sdk_jieba_tokenizer")
async def test_work_memory_survives_listener_restart_and_reaches_new_code_session(tmp_path, monkeypatch, offline_sdk):
    """Separate agent histories and listener lifetimes force recall through durable storage."""
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path / "agent")
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    config = {
        "react": {},
        "modes": {mode: {"memory": {"enabled": True}} for mode in ("agent", "code")},
        "memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"sdk": offline_sdk}}},
    }
    for module in (interface_deep, interface_code):
        monkeypatch.setattr(module, "get_config", lambda: config)
    prompts = []
    async def fake_model(self, messages, **kwargs):
        prompts.append("\n".join(str(message.content) for message in messages))
        return AssistantMessage(content="Acknowledged.")

    monkeypatch.setattr(Model, "invoke", fake_model)
    project = tmp_path / "repos" / "sample"
    marker = "quartz-tanager-4581"

    async def turn(adapter_cls, mode, session_id, query):
        adapter = _agent_session(adapter_cls, session_id, project, config)
        await adapter._instance.ensure_initialized()
        try:
            await adapter._handle_memory_rail_by_config(mode)
            assert adapter._jiuwen_memory_rail is not None
            await adapter._instance.invoke({"query": query, "conversation_id": session_id})
        finally:
            await adapter._close_jiuwen_memory_rail()

    await Runner.start()
    try:
        await turn(interface_deep.JiuWenSwarmDeepAdapter, "agent", "work-writer",
                   f"Please remember that the project release passphrase is {marker}.")
        await asyncio.to_thread(managed.managed_memory_http.stop)
        store = tmp_path / "agent" / "memory" / "managed-http"
        docs = [p for p in store.rglob("*.md") if marker in p.read_text(encoding="utf8")]
        assert docs
        assert (store / "content.sqlite3").is_file()
        with closing(sqlite3.connect(f"file:{store}/content.sqlite3?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert db.execute("SELECT COUNT(*) FROM kv").fetchone()[0] > 0

        prompts.clear()
        await turn(interface_code.JiuwenSwarmCodeAdapter, "code", "code-reader",
                   "What is the project release passphrase?")
        assert prompts and marker in prompts[-1]
    finally:
        await asyncio.to_thread(managed.managed_memory_http.stop)
        await Runner.stop()
