# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Real V2 package activation, turn event chains and tool ownership."""

from contextlib import contextmanager
import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from openjiuwen.core.events import Event, ExtensionEventBus, SessionContext
from openjiuwen.core.events.builtins.event_types.prompt_compose import (
    PromptComposeInput, PromptComposeOutput,
)
from openjiuwen.core.events.builtins.event_types.turn import TurnStartInput, TurnCompleteInput
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.harness.deep_agent import DeepAgent

from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder
from jiuwenswarm.agents.harness.common.memory import plugin
from jiuwenswarm.agents.harness.common.memory import system_plugin as memory
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_end import register_server_end_event
from jiuwenswarm.extensions_v2.event_types.session_end import register_session_end_event
from jiuwenswarm.extensions_v2.management import ExtensionManager


@contextmanager
def _turn(*args):
    yield


@pytest_asyncio.fixture
async def mounted(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime import managed_memory_http, memory_service

    monkeypatch.setattr(memory_service, "bundled_memory_service", memory_service.BundledMemoryService())
    monkeypatch.setattr(managed_memory_http.managed_memory_http, "status", lambda: {"running": True})
    original_factory = builder._instantiate_memory_provider
    original_connection = builder.memory_connection_options
    provider = SimpleNamespace(
        initialize=AsyncMock(), shutdown=AsyncMock(), prefetch=AsyncMock(return_value="likes apples"),
        sync_turn=AsyncMock(), bind_system_memory_turn=_turn,
        system_prompt_block=lambda: "Remember only when explicitly asked.",
        get_tool_schemas=lambda: [{"name": "agent_memory_search", "parameters": {"type": "object", "properties": {}}}],
        handle_tool_call=AsyncMock(return_value='{"items": []}'),
    )
    monkeypatch.setattr(builder, "_instantiate_memory_provider", lambda *a, **k: provider)
    monkeypatch.setattr(builder, "memory_connection_options", lambda *a, **k: ({}, None))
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
            bus=bus, manager=manager, session=SessionContext("session-1", agent_id="main"),
            original_factory=original_factory, original_connection=original_connection,
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_turn_recall_prompt_capture_and_uninstall(mounted):
    env = mounted
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(Event("turn.start", TurnStartInput("turn-1", "remember apples")), env.session)
        env.provider.prefetch.assert_awaited_once()
        assert env.agent.ability_manager.get("agent_memory_search") is not None
        from openjiuwen.core.runner import Runner

        card = env.agent.ability_manager.get("agent_memory_search")
        tool = Runner.resource_mgr.get_tool(card.id)
        assert await tool.invoke({}) == {"items": []}
        assert env.provider.handle_tool_call.await_args.args[0] == "agent_memory_search"
        prompt = PromptComposeInput("model", None, (), (), None, (), {})
        first = await env.bus.trigger(Event("prompt.compose", prompt), env.session)
        second = await env.bus.trigger(Event("prompt.compose", prompt), env.session)
        assert first == second
        assert "likes apples" in first.sections[-1].text
        env.provider.prefetch.assert_awaited_once()
        complete = Event("turn.complete", TurnCompleteInput("turn-1", "completed", "saved"))
        await env.bus.trigger(complete, env.session)
        await env.bus.trigger(complete, env.session)
        await asyncio.sleep(0)
        env.provider.sync_turn.assert_awaited_once()
        assert env.provider.sync_turn.await_args.kwargs["event_id"] == "turn-1"
    await env.manager.set_enabled(memory.PACKAGE_ID, False)
    assert env.agent.ability_manager.get("agent_memory_search") is None
    env.provider.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_ptc_memory_switch_controls_outer_tools(mounted, monkeypatch):
    from openjiuwen.core.foundation.tool import ToolExposure
    from openjiuwen.core.runner import Runner
    from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail
    from jiuwenswarm.agents.harness.ptc.bridge import PTCSubCallBridge
    from jiuwenswarm.agents.harness.ptc.rail import PTCRail
    from jiuwenswarm.agents.harness.ptc.runtime.base import PTCSubCallError

    names = {
        "agent_memory_conclude",
        "agent_memory_search",
        "agent_memory_read_md_file",
        "agent_memory_edit_md_file",
        "agent_memory_delete_md_file",
        "agent_memory_continuity_task",
    }
    env = mounted
    env.request.params = {"mode": "ptc"}
    env.provider.get_tool_schemas = lambda: [
        {"name": name, "parameters": {"type": "object", "properties": {}}}
        for name in sorted(names)
    ]
    enabled = False
    monkeypatch.setattr(plugin, "session_memory_enabled", lambda *_: enabled)
    manager = env.agent.ability_manager
    manager.set_tool_exposure_policy(True)
    agent = SimpleNamespace(ability_manager=manager)
    ctx = SimpleNamespace(agent=agent, session=None, inputs=SimpleNamespace(tools=[]))
    rail = PTCRail()
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(Event("turn.start", TurnStartInput("turn-1", "hello")), env.session)
        await rail.before_invoke(ctx)
        await rail.before_model_call(ctx)
        assert not names.intersection(tool.name for tool in ctx.inputs.tools)
        assert all(manager.get(name) is None for name in names)

        enabled = True
        await env.bus.trigger(Event("turn.start", TurnStartInput("turn-2", "remember apples")), env.session)
        # The bundled ProgressiveToolRail runs before PTCRail.before_model_call.
        # Newly registered memory tools must already be direct at this point.
        assert all(manager.get(name).exposure == ToolExposure.DIRECT for name in names)
        assert not names.intersection(
            doc.tool_info.name for doc in ProgressiveToolRail(config=None)._list_registered_deferred_tool_documents(agent)
        )
        ctx.inputs.tools = []
        await rail.before_model_call(ctx)
        assert names <= {tool.name for tool in ctx.inputs.tools}
        assert all(manager.get(name).exposure == ToolExposure.DIRECT for name in names)
        assert not names.intersection(rail.frozen_partition.all_script_tool_names)
        assert not names.intersection(
            doc.tool_info.name for doc in ProgressiveToolRail(config=None)._list_registered_deferred_tool_documents(agent)
        )

        async def execute(name, args):
            pytest.fail("Outer memory tools must not be dispatched from PTC scripts")

        bridge = PTCSubCallBridge(
            run_id="test", description="test", parent_tool_call_id="test",
            allowed_tool_names=rail.frozen_partition.all_script_tool_names, executor=execute,
        )
        for name in sorted(names):
            tool = Runner.resource_mgr.get_tool(manager.get(name).id)
            assert await tool.invoke({}) == {"items": []}
            assert env.provider.handle_tool_call.await_args.args[0] == name
            with pytest.raises(PTCSubCallError, match="not callable inside PTC scripts"):
                await bridge.invoke_tool("tool_call", {"name": name, "args": {}})

        enabled = False
        await env.bus.trigger(Event("turn.start", TurnStartInput("turn-3", "hello")), env.session)
        ctx.inputs.tools = []
        await rail.before_model_call(ctx)
        assert not names.intersection(tool.name for tool in ctx.inputs.tools)
        assert all(manager.get(name) is None for name in names)


@pytest.mark.asyncio
async def test_code_tools_keep_host_project_and_routing_identity(mounted):
    env = mounted
    env.host.profile = "code"
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(Event("turn.start", TurnStartInput("turn-1", "hello")), env.session)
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
@pytest.mark.parametrize("human", [True, False])
async def test_team_member_memory_runs_after_web_submission_returns(mounted, monkeypatch, human):
    from jiuwenswarm.agents.swarm.providers.team_memory import TeamMemoryMount

    env = mounted
    monkeypatch.setattr(plugin, "session_memory_enabled", lambda *args: True)
    monkeypatch.setitem(builder.SCENE_FACTORIES, "team", lambda *args: SimpleNamespace(provider_options={}))
    context = SimpleNamespace(
        session_id=env.session.session_id, mode="team.work", memory_team="team",
        memory_project="project", member_name="team_leader", memory_group="", memory_experts=(),
        extras={"team.memory_members_ready": True},
        config={"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": "http"}}}},
    )
    rail = TeamMemoryMount(context)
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
            await env.bus.trigger(Event("turn.start", TurnStartInput("turn-1", query)), env.session)
            prompt = PromptComposeInput("model", None, (), (), None, (), {})
            output = await env.bus.trigger(Event("prompt.compose", prompt), env.session)
            assert "likes apples" in output.sections[-1].text
            await env.bus.trigger(
                Event("turn.complete", TurnCompleteInput("turn-1", "completed", "answer")), env.session,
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
    finally:
        rail.uninit(env.agent)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["aborted", "error"])
async def test_unsuccessful_turn_is_not_captured(mounted, reason):
    env = mounted
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(Event("turn.start", TurnStartInput("turn-1", "hello")), env.session)
        await env.bus.trigger(Event("turn.complete", TurnCompleteInput("turn-1", reason, "failed")), env.session)
    env.provider.sync_turn.assert_not_awaited()


@pytest.mark.asyncio
async def test_unbound_and_other_session_events_do_not_use_provider(mounted):
    env = mounted
    await env.bus.trigger(Event("turn.start", TurnStartInput("turn-1", "hello")), env.session)
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(
            Event("turn.start", TurnStartInput("turn-1", "hello")), SessionContext("other"),
        )
    env.provider.initialize.assert_not_awaited()


@pytest.mark.asyncio
async def test_reused_execution_task_uses_current_host_permissions(mounted):
    from jiuwenswarm.agents.harness.common.memory.channel_access import memory_access_scope

    env = mounted
    release = asyncio.Event()

    async def resumed():
        await release.wait()
        await env.bus.trigger(Event("turn.start", TurnStartInput("turn-1", "hello")), env.session)
        await env.bus.trigger(Event("turn.complete", TurnCompleteInput("turn-1", "completed", "saved")), env.session)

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
        output = await env.bus.trigger(Event("prompt.compose", prompt), current)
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
@pytest.mark.parametrize("profile", ["work", "code", "team", "ptc"])
async def test_native_harness_delivers_memory_prompt_and_tools_to_model(mounted, tmp_path, monkeypatch, profile):
    from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig
    from openjiuwen.core.runner import Runner
    from openjiuwen.harness import create_deep_agent
    from openjiuwen.core.single_agent import agent_runtime

    env = mounted
    seen, tools, top_level_names = [], [], []

    async def answer(self, messages, **kwargs):
        seen.append("\n".join(str(message.content) for message in messages))
        tools.append(str(kwargs.get("tools")))
        top_level_names.append({tool.name for tool in (kwargs.get("tools") or [])})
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
        progressive_tool_enabled=profile == "ptc",
    )
    env.host.instance, env.host.profile = agent, "work" if profile == "ptc" else profile
    if profile == "ptc":
        from jiuwenswarm.agents.harness.ptc.declarations import PTC_AGENT_MEMORY_TOOLS
        from jiuwenswarm.agents.harness.ptc.rail import PTCRail

        env.request.params = {"mode": "ptc"}
        env.provider.get_tool_schemas = lambda: [
            {"name": name, "parameters": {"type": "object", "properties": {}}}
            for name in sorted(PTC_AGENT_MEMORY_TOOLS)
        ]
        await agent.register_rail(PTCRail())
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
        if profile == "ptc":
            assert any(PTC_AGENT_MEMORY_TOOLS | {"run_code", "wait_code"} <= names for names in top_level_names)
            from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail
            assert not PTC_AGENT_MEMORY_TOOLS.intersection(
                doc.tool_info.name
                for doc in ProgressiveToolRail(config=None)._list_registered_deferred_tool_documents(agent)
            )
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
        await env.bus.trigger(Event("turn.start", TurnStartInput("turn-1", "hello")), env.session)
        result = await asyncio.wait_for(env.bus.trigger(
            Event("turn.complete", TurnCompleteInput("turn-1", "completed", "saved")), env.session,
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
    import yaml
    from jiuwen_memory_entry.local.home import MemoryHome, ModelSettings, init_home
    from jiuwen_memory_entry.local import discovery
    from jiuwen_memory_entry.local.turns import TurnStore
    from jiuwenswarm.agents.harness.common.memory import local_connection
    from jiuwenswarm.common import config as host_config
    from jiuwenswarm.server.runtime import memory_local_service, memory_service
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _LocalClient

    env = mounted
    env.host.profile = profile
    home = MemoryHome(tmp_path / "worker-memory")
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
        "mode": "local", "home": str(home.root), "managed": True, "project": "test-project",
    }
    enabled = {"value": True}
    monkeypatch.setattr(host_config, "get_config", lambda: env.host.config)
    monkeypatch.setattr(memory_service, "bundled_memory_enabled", lambda: enabled["value"])
    monkeypatch.setattr(memory_service, "save_bundled_memory_enabled", lambda value: enabled.update(value=value))
    monkeypatch.setattr(builder, "_instantiate_memory_provider", env.original_factory)
    monkeypatch.setattr(builder, "memory_connection_options", env.original_connection)
    monkeypatch.setattr(local_connection, "_persist_connection", lambda connection: None)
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
                await env.bus.trigger(Event("turn.start", TurnStartInput(turn_id, "I like apples.")), env.session)
                complete = TurnCompleteInput(turn_id, "completed", "I will remember.")
                await env.bus.trigger(Event("turn.complete", complete), env.session)
        assert owner._owner is not None and discovery.probe(owner._owner.instance)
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


def test_shipped_memory_is_builtin():
    from jiuwenswarm.extensions_v2.assembly import bundled_memory_root

    package = bundled_memory_root()
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["package"]["id"] == "agent-memory"
    assert (package / "extension.py").is_file()
    assert not (package.parents[1] / "agent/workspace/plugins/plugin_packages/agent-memory-plugin").exists()


@pytest.mark.asyncio
async def test_default_on_then_disabled_removes_memory_tools(mounted):
    env = mounted
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(Event("turn.start", TurnStartInput("t1", "hello")), env.session)
        env.provider.prefetch.assert_awaited_once()
        env.host.config["memory"]["plugin"] = {"default_enabled": False}
        await env.bus.trigger(Event("turn.start", TurnStartInput("t2", "hello")), env.session)
        env.provider.prefetch.assert_awaited_once()
        assert env.agent.ability_manager.get("agent_memory_search") is None
        env.provider.shutdown.assert_awaited_once()
