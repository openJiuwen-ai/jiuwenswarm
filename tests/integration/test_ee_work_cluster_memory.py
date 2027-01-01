# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Run with the agent-memory release checkout on PYTHONPATH for its EE launcher."""

import asyncio
import json
import runpy
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest
import pytest_asyncio
from openjiuwen.agent_teams.harness import HarnessState, NativeHarness
from openjiuwen.core.common.run_context import RunContext
from openjiuwen.core.events import Event, ExtensionEventBus, SessionContext
from openjiuwen.core.events.builtins.event_types.turn import TurnCompleteInput, TurnStartInput
from openjiuwen.core.foundation.llm import (
    AssistantMessage, AssistantMessageChunk, Model, ModelClientConfig, ModelRequestConfig, ToolCall,
)
from openjiuwen.core.runner import Runner
from openjiuwen.core.session import InteractiveInput
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.single_agent.agent_runtime import get_agent_runtime
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.deep_agent import DeepAgent
from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec, TeamModelConfig, WorkspaceSpec

from jiuwenswarm.agents.harness.common.memory import plugin, system_plugin
from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import build_jiuwen_memory_rail
from jiuwenswarm.agents.harness.common.memory.team_memory_members import prepare_team_memory
from jiuwenswarm.agents.harness.common.rails.ask_user_rail import StructuredAskUserRail
from jiuwenswarm.agents.harness.common.rails.symphony.orchestration_rail import SymphonyOrchestrationRail
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.agents.swarm.providers.team_memory import _team_identity, build_team_memory
from jiuwenswarm.common.coding_memory_paths import resolve_coding_memory_project_name
from jiuwenswarm.common.team_memory_binding import team_memory_user_context
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_end import register_server_end_event
from jiuwenswarm.extensions_v2.event_types.session_end import register_session_end_event
from jiuwenswarm.extensions_v2.management import ExtensionManager


@pytest.fixture
def enterprise_memory(tmp_path, monkeypatch, request):
    memory = pytest.importorskip("jiuwen_memory")
    ee = Path(memory.__file__).resolve().parents[1] / "docker/jiuwenswarm-ee"
    if not (ee / "serve.py").is_file():
        pytest.skip("EE launcher requires the agent-memory source checkout")
    launcher = runpy.run_path(str(ee / "serve.py"))
    layer = launcher["load_layer"](str(ee / "config.example.yml"))
    api = layer["memory_api"]
    api["markdown_store"]["default"]["params"]["root"] = str(tmp_path / "memory")
    api["tokenizer"]["default"] = {"target": "whitespace"}
    security = api["security"]["default"]["params"]
    security["authenticator"]["params"]["gateway_key"] = "test-key"
    # Scripted turns issue all prefetch requests back-to-back without model latency.
    security["rate_limiter"] = {"target": "token_bucket", "params": {"capacity": 100}}
    if request.param == "index":
        layer["memory_api"] = {
            "engine": {"default": "agent"}, "globals": {"write_document": False},
            "security": api["security"],
        }
    config = launcher["load_config"]([launcher["OFFLINE"], layer])
    with closing(launcher["EnterpriseHttpServer"].build(config)) as server:
        server.gateway_key = "test-key"
        server.portal_enabled = False
        writes = []
        invoke = server.invoke_memory_request

        def record_writes(verb, payload, security, *, headers=None):
            if verb == "add":
                writes.append(payload["system_metadata"].get("record_kind"))
            return invoke(verb, payload, security, headers=headers)

        monkeypatch.setattr(server, "invoke_memory_request", record_writes)
        with ThreadingHTTPServer(("127.0.0.1", 0), server.handler_cls()) as httpd:
            thread = Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
                monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
                monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
                monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", f"http://127.0.0.1:{httpd.server_port}")
                monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "test-key")
                with TenantContext.scoped(build_tenant_key("org", "bot", "alice"),
                                          group_id="org", bot_id="bot", user_id="alice"):
                    yield writes
            finally:
                httpd.shutdown()
                thread.join(timeout=5)


@pytest_asyncio.fixture
async def cluster(enterprise_memory, tmp_path, monkeypatch):
    """Install the shipped V2 system extension on the real Core event bus."""
    bus = ExtensionEventBus()
    register_server_end_event(bus)
    register_session_end_event(bus)
    manager = ExtensionManager(tmp_path / "installed", report_path=tmp_path / "report.yaml")

    async def cleanup(package_id, generation, reason):
        await system_plugin.cleanup_memory_package(package_id, generation)

    await Runner.start()
    previous = Runner.get_extension_bus()
    try:
        await manager.init(bus, cleanup_callbacks=(cleanup,))
        root = Path(system_plugin.__file__).resolve().parents[4] / "resources/builtin_extension_pks"
        result = await manager.install([root / "agent-memory"])
        assert result[0].status == "SUCCESS", result
        monkeypatch.setattr(assembly, "get_extension_manager", lambda: manager)
        Runner.set_extension_bus(bus)
        yield await _work_leader(monkeypatch)
    finally:
        Runner.set_extension_bus(previous)
        await manager.shutdown()
        await Runner.stop()


@asynccontextmanager
async def _cluster_invoker(native, tmp_path, rails, session_id):
    model = TeamModelConfig(model_client_config=ModelClientConfig(
        client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1/v1",
    ), model_request_config=ModelRequestConfig(model="offline"))
    if not native:
        direct = create_deep_agent(
            model=model.build(), workspace=str(tmp_path), rails=rails, auto_create_workspace=False,
            enable_task_loop=False, add_general_purpose_agent=False, enable_read_image_multimodal=False,
        )

        async def invoke(text, *, human=False):
            inputs = {"query": text, "conversation_id": session_id}
            if human:
                inputs["run"] = {"context": team_memory_user_context(None, text)}
            return await direct.invoke(inputs)

        yield invoke
        return

    card = AgentCard(id="test-leader", name="leader")
    session = create_agent_session(session_id=session_id, card=card)
    spec = DeepAgentSpec(
        card=card, model=model, workspace=WorkspaceSpec(root_path=str(tmp_path)), auto_create_workspace=False,
        enable_task_loop=True, enable_read_image_multimodal=False,
    )
    # Work's orchestration rail copies run_context before the memory rail runs.
    agent = NativeHarness(spec, extra_rails=[SymphonyOrchestrationRail(), *rails])
    idle = asyncio.Event()

    async def on_state(new):
        if new is HarnessState.IDLE:
            idle.set()

    async def send(text, *, human=False):
        context = team_memory_user_context(RunContext(), text) if human else None
        original_extra = dict(context.extra) if context is not None else None
        idle.clear()
        await agent.send(text, run_context=context)
        await asyncio.wait_for(idle.wait(), timeout=15)
        if context is not None:
            assert context.extra == original_extra

    try:
        await agent.subscribe(on_state=on_state)
        await session.pre_run()
        await agent.start(session=session)
        yield send
    finally:
        await agent.dispose()
        await session.post_run()


async def _work_leader(monkeypatch):
    config = {"memory": {"builtin": {"provider": "legacy"}}}
    monkeypatch.setattr(plugin, "get_config", lambda: config)
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None)
    ctx = SwarmBuildContext(
        session_id="cluster", mode="team.work.normal", role="leader", member_name="leader",
        config=config, memory_project="alice:default", memory_team="alice:team",
    )
    assert await prepare_team_memory(ctx)
    return ctx


@pytest.mark.asyncio
@pytest.mark.parametrize(("enterprise_memory", "native"), [
    ("document", False), ("document", True), ("index", True),
], indirect=["enterprise_memory"])
async def test_enterprise_work_cluster_owner_recall_and_schedule(cluster, enterprise_memory, tmp_path, monkeypatch, native):
    from jiuwen_memory.common.llm.llm_impl.echo_llm import EchoLLM

    monkeypatch.setattr(EchoLLM, "chat", lambda *args, **kwargs: "[]")
    ctx = cluster
    config = ctx.config
    assert _team_identity(ctx)[1]["ordinary_project"] == "default"
    for other in (replace(ctx, role="teammate"), replace(ctx, memory_project="bob:default"),
                  replace(ctx, memory_group="review", memory_experts=("leader",))):
        assert "ordinary_project" not in _team_identity(other)[1]

    preference = "写周报以星辰计划开头，先写风险再写进度。"
    query = "请记住，我今年年底要去杭州参加青屿项目评审会，议题是电池定价。"
    work = build_jiuwen_memory_rail({"memory": {"builtin": {"jiuwen": plugin.external_memory_options(config)}}})
    await work._provider.initialize(user_id="alice", agent_id="main_agent", scope_id="org", session_id="")
    prompts = []
    write_pending = False

    async def scripted_model(self, messages, **kwargs):
        nonlocal write_pending
        prompts.append("\n".join(str(message.content) for message in messages))
        if write_pending:
            write_pending = False
            return AssistantMessage(content="", tool_calls=[ToolCall(
                id="save", name="team_memory_write", type="function",
                arguments=json.dumps({"kind": "personal_daily", "content": query}),
            )])
        return AssistantMessage(content="OK")

    async def scripted_stream(self, messages, **kwargs):
        result = await scripted_model(self, messages, **kwargs)
        yield AssistantMessageChunk(content=result.content, tool_calls=result.tool_calls)

    monkeypatch.setattr(Model, "invoke", scripted_model)
    monkeypatch.setattr(Model, "stream", scripted_stream)
    rails = build_team_memory({}, ctx)
    try:
        async with _cluster_invoker(native, tmp_path, rails, ctx.session_id) as invoke:
            await work._provider.handle_tool_call("agent_memory_conclude", {"conclusion": preference})
            await invoke("帮我写一份周报", human=True)
            await system_plugin.drain_system_memory_writes()
            assert preference in prompts[0]
            assert "personal_daily" in prompts[0]
            enterprise_memory.clear()
            write_pending = True
            # A rejected personal write must not suppress the assignment's team extraction.
            await invoke(query)
            await system_plugin.drain_system_memory_writes()
            assert enterprise_memory == [None]
            enterprise_memory.clear()
            write_pending = True
            await invoke(query, human=True)
            await system_plugin.drain_system_memory_writes()
            assert enterprise_memory == ["personal_daily"]
            assert query in await work._provider.prefetch("我今年年底有什么会议安排？")
            # The same scheduler must not carry authorization into the next assignment.
            write_pending = True
            await invoke(query)
            await system_plugin.drain_system_memory_writes()
            assert not write_pending
            assert enterprise_memory == ["personal_daily", None]
            extension = next(value for value in system_plugin._EXTENSIONS.values() if value._sessions)
            state, = extension._sessions.values()
            assert "team_memory_search" in state.tools and "team_memory_write" in state.tools
            assert "personal_daily" in state.tools["team_memory_write"].input_params["properties"]["kind"]["enum"]
            assert "agent_memory_conclude" not in state.tools
            assert ("team_memory_read" in state.tools) == state.provider._client.collective_document
            denied = await state.provider.handle_tool_call(
                "team_memory_write", {"kind": "personal_daily", "content": query},
            )
            assert not json.loads(denied)["success"]
    finally:
        await work._provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(("enterprise_memory", "delivery"), [
    ("index", False), ("document", False), ("index", True),
], indirect=["enterprise_memory"])
async def test_personal_daily_survives_ask_user_resume(cluster, enterprise_memory, tmp_path, monkeypatch, delivery):
    from jiuwen_memory.common.llm.llm_impl.echo_llm import EchoLLM

    ctx = cluster
    rails = build_team_memory({}, ctx)
    query = "请记住，我今年年底要去杭州参加项目评审会。"
    questions = ["具体是哪一天？", "出发时间？"]
    assignment = "核对清单"
    normal = "本次评审采用双人复核流程。"
    replies = iter(["已记录安排。", *(["清单已核对"] if delivery else []), "已确认复核流程。"])
    calls = iter([
        ToolCall(id="save", name="team_memory_write", type="function",
                 arguments=json.dumps({"kind": "personal_daily", "content": query})),
        *(ToolCall(id=f"ask-{i}", name="ask_user", type="function", arguments=json.dumps({
            "query": question, "questions": [{"header": "行程", "question": question}],
        })) for i, question in enumerate(questions)),
    ])

    async def scripted_model(self, messages, **kwargs):
        call = next(calls, None)
        if call:
            return AssistantMessage(content="", tool_calls=[call])
        return AssistantMessage(content=next(replies))

    extracted = []

    def extract(_self, messages, **_kwargs):
        extracted.extend(json.loads(messages[-1].content)["source_segments"])
        return "[]"

    monkeypatch.setattr(EchoLLM, "chat", extract)
    monkeypatch.setattr(Model, "invoke", scripted_model)
    async with _cluster_invoker(False, tmp_path, [*rails, StructuredAskUserRail()], ctx.session_id) as invoke:
        result = await invoke(query, human=True)
        for i, value in enumerate(("12 月 20 日", "上午九点")):
            assert result["result_type"] == "interrupt"
            answer = InteractiveInput()
            answer.update(f"ask-{i}", {"answers": {questions[i]: value}})
            result = await invoke(answer)
        assert result["result_type"] == "answer"
        await system_plugin.drain_system_memory_writes()
        assert enterprise_memory == ["personal_daily"]
        if delivery:
            # An independent assignment keeps its evidence, never the private reply.
            await invoke(assignment)
            await system_plugin.drain_system_memory_writes()
            assert [item["text"] for item in extracted] == [assignment, "清单已核对"]
            extracted.clear()
        # A new human turn in the same session must still reach collective extraction.
        enterprise_memory.clear()
        await invoke(normal, human=True)
        await system_plugin.drain_system_memory_writes()
        assert enterprise_memory == [None]
        assert [item["text"] for item in extracted] == [normal, "已确认复核流程。"]


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise_memory", ["index"], indirect=True)
async def test_personal_daily_is_bound_to_the_invoking_turn(cluster, enterprise_memory, monkeypatch):
    """Two overlapping callbacks on one member must not suppress each other's capture."""
    from jiuwen_memory.common.llm.llm_impl.echo_llm import EchoLLM

    agent = DeepAgent(AgentCard(id="lead", name="lead"))
    session = SessionContext(cluster.session_id, agent_id=agent.card.id)
    bus = Runner.get_extension_bus()
    _, mount = build_team_memory({}, cluster)
    private = "请记住，我年底去杭州。"
    shared = "评审改用双人复核。"
    extracted = []

    def extract(_self, messages, **_kwargs):
        extracted.extend(json.loads(messages[-1].content)["source_segments"])
        return "[]"

    @asynccontextmanager
    async def invocation(text):
        inputs = SimpleNamespace(run_context=team_memory_user_context(None, text))
        callback = SimpleNamespace(agent=agent, inputs=inputs, extra={})
        await mount.before_invoke(callback)
        try:
            yield
        finally:
            await mount.after_invoke(callback)

    monkeypatch.setattr(EchoLLM, "chat", extract)
    get_agent_runtime().bind(cluster.session_id, agent)
    mount.init(agent)
    try:
        async with invocation(private):
            await bus.trigger(Event("turn.start", TurnStartInput("a", private)), session)
            async with invocation(shared):
                await bus.trigger(Event("turn.start", TurnStartInput("b", shared)), session)
            tool = Runner.resource_mgr.get_tool(agent.ability_manager.get("team_memory_write").id)
            # Identical text from another invocation must not borrow the active turn.
            inputs = SimpleNamespace(run_context=team_memory_user_context(None, private))
            other = SimpleNamespace(agent=agent, inputs=inputs, extra={})
            await mount.before_task_iteration(other)
            try:
                denied = await tool.invoke({"kind": "personal_daily", "content": private})
                assert not denied["success"]
            finally:
                await mount.after_task_iteration(other)
            result = await tool.invoke({"kind": "personal_daily", "content": private})
            assert result["written"]
            await bus.trigger(Event("turn.complete", TurnCompleteInput("a", "completed", "已记录行程")), session)
        async with invocation(""):
            await bus.trigger(Event("turn.complete", TurnCompleteInput("b", "completed", "已确认流程")), session)
        await system_plugin.drain_system_memory_writes()
        assert enterprise_memory == ["personal_daily", None]
        assert [item["text"] for item in extracted] == [shared, "已确认流程"]
    finally:
        mount.uninit(agent)
        get_agent_runtime().unbind(cluster.session_id, agent)


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise_memory", ["index", "document"], indirect=True)
async def test_cluster_project_recall_uses_the_host_project(enterprise_memory, tmp_path, monkeypatch):
    from jiuwen_memory.common.llm.llm_impl.echo_llm import EchoLLM

    project_dir = str(tmp_path / "payments")
    project = resolve_coding_memory_project_name(project_dir)
    ctx = SwarmBuildContext(
        session_id="cluster", mode="team.work.normal", role="teammate", member_name="reviewer",
        config={}, project_dir=project_dir, memory_project=f"alice:{project}", memory_team="alice:team",
        memory_group="finance", memory_experts=("reviewer",),
    )
    assert await prepare_team_memory(ctx)
    subject, binding = _team_identity(ctx)
    assert subject == "finance:reviewer"
    config = {"memory": {"builtin": {"jiuwen": plugin.external_memory_options({})}}}
    writer = build_jiuwen_memory_rail(
        config, scene="team", project=ctx.memory_project, team_binding=binding, collective_agent=subject,
    )._provider
    reader = build_jiuwen_memory_rail(config, project=project)._provider
    decision = "retail transfers require two approvals"
    diary = "retail team meeting tomorrow"

    def extract(_self, messages, **_kwargs):
        source, = json.loads(messages[-1].content)["source_segments"]
        return json.dumps([{
            "kind": "experience", "destination": "project", "source_id": source["id"],
            "evidence": source["text"], "content": decision,
        }])

    try:
        await writer.initialize(scope_id="org", user_id="alice", agent_id=subject, session_id="")
        await reader.initialize(scope_id="org", user_id="alice", agent_id="main_agent", session_id="")
        with monkeypatch.context() as patch:
            patch.setattr(EchoLLM, "chat", extract)
            result = await writer.sync_turn("", "", sources=[{"id": "u", "role": "user", "text": decision}])
            assert result and result["stored"]
        written = await writer.handle_tool_call("team_memory_write", {"kind": "daily", "content": diary})
        assert json.loads(written)["written"]
        assert enterprise_memory == [None, "daily"]
        prompt = await reader.prefetch("retail")
        assert decision in prompt and diary not in prompt
        matches = await reader.handle_tool_call("agent_memory_search", {"query": "retail"})
        assert decision in matches and diary not in matches
        assert decision not in await reader.prefetch("retail", project="other")
        other = await reader.handle_tool_call("agent_memory_search", {"query": "retail", "project": "other"})
        assert json.loads(other)["success"] and decision not in other
        with TenantContext.scoped(build_tenant_key("org", "bot", "bob"),
                                  group_id="org", bot_id="bot", user_id="bob"):
            other_config = {"memory": {"builtin": {"jiuwen": plugin.external_memory_options({})}}}
            outsider = build_jiuwen_memory_rail(other_config, project=project)._provider
            try:
                await outsider.initialize(scope_id="org", user_id="bob", agent_id="main_agent", session_id="")
                hits = await outsider.handle_tool_call("agent_memory_search", {"query": "retail"})
                assert json.loads(hits)["success"] and decision not in hits
            finally:
                await outsider.shutdown()
    finally:
        await reader.shutdown()
        await writer.shutdown()
