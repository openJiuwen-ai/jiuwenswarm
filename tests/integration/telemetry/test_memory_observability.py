# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Offline integration. Only the model and memory service are local fixtures."""

import asyncio
import json
from contextlib import ExitStack, suppress

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, AssistantMessageChunk
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.runner import Runner
from openjiuwen.core.runner.callback.events import LLMCallEvents
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.extensions.observability.config import ObservabilityConfig
from openjiuwen.extensions.observability.semconv import (
    GEN_AI_TOOL_CALL_ARGUMENTS,
    OJ_AGENT_MODE,
    OJ_REQUEST_ID,
    OJ_SESSION_ID,
)
from openjiuwen.extensions.observability.setup import (
    get_tracer,
    init_observability,
    shutdown_observability,
)
from openjiuwen.extensions.observability.span_context import (
    MEMORY_TRACER_NAME,
    get_bound_root_span,
    reset_state,
)
from openjiuwen.harness.deep_agent import DeepAgent
from openjiuwen.harness.observability import (
    AgentObservabilityRail,
    acquire_observability,
    close_agent_run_span,
    open_agent_run_span,
    release_observability,
)
from openjiuwen.harness.rails.memory.external_memory_rail import (
    ExternalMemoryRail,
    drain_external_memory,
)
from openjiuwen.harness.schema.config import DeepAgentConfig
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from jiuwenswarm.agents.harness import agent_observability
from jiuwenswarm.common.mode_matrix import SINGLE_AGENT_CANONICAL_MODES
from jiuwenswarm.observability.config import TrajectoryStoreSettings
from jiuwenswarm.observability.runtime import (
    shutdown_trajectory_runtime,
    sync_trajectory_runtime,
)
from jiuwenswarm.observability.store import AsyncTrajectoryReader
from jiuwenswarm.server.runtime.skill_turbo.environment import SkillTurboEnvironment
from jiuwenswarm.server.runtime.skill_turbo.executor import SkillTurboExecutor
from jiuwenswarm.telemetry.span_registry import SpanRegistryProcessor


class _Provider:
    """插件只用原生 OpenTelemetry 写业务结果，不接收任何上报对象。"""

    name = "fixture"

    def __init__(self):
        self.calls = []
        self.release = asyncio.Event()
        self.entered = []
        self.inflight = 0
        self.max_inflight = 0
        self.barrier_timeouts = 0
        self.barrier_queries: set[str] = set()
        self.barrier = asyncio.Event()

    async def initialize(self, **config):
        self.calls.append("initialize")

    def get_tool_schemas(self):
        return [
            {
                "name": "external_memory_search",
                "description": "Search memory",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
            }
        ]

    def system_prompt_block(self):
        return "Use external_memory_search for saved preferences."

    async def prefetch(self, query, **kwargs):
        self.calls.append("prefetch")
        return ""

    async def handle_tool_call(self, tool_name, args):
        self.calls.append("tool")
        query = args.get("query")
        self.entered.append(query)
        if query in self.barrier_queries:
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
            if self.inflight == len(self.barrier_queries):
                self.barrier.set()
            try:
                await asyncio.wait_for(self.barrier.wait(), timeout=3)
            except TimeoutError:
                self.barrier_timeouts += 1
            finally:
                self.inflight -= 1
        with ExitStack() as scopes:
            child = None
            with suppress(Exception):
                if trace.get_current_span().is_recording():
                    child = scopes.enter_context(
                        get_tracer(MEMORY_TRACER_NAME).start_as_current_span(
                            "vector_search",
                            record_exception=False,
                            set_status_on_exception=False,
                        )
                    )
            if child is not None:
                with suppress(Exception):
                    child.set_attribute("test.query", query)
                    child.add_event("lookup")
        with suppress(Exception):
            tool = trace.get_current_span()
            tool.add_event(f"query.{query}")
            tool.add_event("jiuwen.memory.recall", {"count": 8})
            tool.add_event("jiuwen.memory.filtered", {"count": 3})
        return '{"count":3}'

    async def sync_turn(self, *args, **kwargs):
        await self.release.wait()
        self.calls.append("sync")
        with suppress(Exception):
            trace.get_current_span().add_event("ack", {"count": 1})

    async def shutdown(self):
        pass

    def is_available(self):
        return True


class _Model:
    def __init__(self, queries=None):
        self.search = True
        self.queries = list(queries) if queries is not None else ["language"]

    async def stream(self, **kwargs):
        reply = await self.invoke(**kwargs)
        yield AssistantMessageChunk(content=reply.content, tool_calls=reply.tool_calls)

    async def invoke(self, model=None, messages=None, tools=None, **kwargs):
        framework = Runner.callback_framework
        await framework.trigger(
            LLMCallEvents.LLM_INVOKE_INPUT, model="local", messages=messages
        )
        if self.search:
            self.search = False
            result = AssistantMessage(
                content="",
                tool_calls=[
                    ToolCall(
                        id="lookup" if len(self.queries) == 1 else f"lookup-{index}",
                        type="function",
                        name="external_memory_search",
                        arguments=json.dumps(
                            {"query": query}, separators=(",", ":")
                        ),
                    )
                    for index, query in enumerate(self.queries)
                ],
            )
        else:
            result = AssistantMessage(content="done")
        await framework.trigger(LLMCallEvents.LLM_INVOKE_OUTPUT, result=result)
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_real_agent_search_and_late_sync_are_queryable_by_request(
    tmp_path, stream
):
    sid = f"offline-memory-{stream}"
    mode = min(SINGLE_AGENT_CANONICAL_MODES)
    tp = TracerProvider()
    tp.add_span_processor(SpanRegistryProcessor(max_spans=4096, ttl_seconds=900))
    exporter = InMemorySpanExporter()
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    path = tmp_path / "trajectory.db"
    settings = TrajectoryStoreSettings(
        enabled=True,
        database_path=path,
        retention_days=7,
        queue_size=512,
        batch_size=10,
        flush_interval_ms=10,
        poll_interval_ms=100,
    )
    cfg = ObservabilityConfig(enabled=True, backend="otlp")
    plugin = _Provider()
    rail = ExternalMemoryRail(plugin)
    init_observability(cfg, tracer_provider_override=tp, owns_provider=False)
    agent = None
    try:
        assert acquire_observability(cfg)
        sync_trajectory_runtime(settings, demand="agent")
        agent = DeepAgent(AgentCard(id=sid, name="test", description="Offline test"))
        # Exercise both the fallback Tool callback and the authoritative Ability rail.
        rails = [rail, AgentObservabilityRail()] if stream else [rail]
        agent.configure(
            DeepAgentConfig(rails=rails, enable_task_loop=False, max_iterations=3)
        )
        agent._react_agent.set_llm(_Model())
        roots = []
        for rid in ("A", "B"):
            with ExitStack() as scope:
                root = open_agent_run_span(session_id=sid, request_id=rid, mode=mode)
                assert root is not None
                roots.append(root)
                scope.callback(close_agent_run_span, root, session_id=sid)
                if rid == "B":
                    plugin.release.set()
                    await asyncio.wait_for(rail._sync_task, timeout=3)
                inputs = {"query": "check language", "conversation_id": sid}
                if stream:
                    assert [chunk async for chunk in agent.stream(inputs)]
                else:
                    await agent.invoke(inputs)
                assert rail._sync_task is not None
            assert get_bound_root_span() is None
        await asyncio.wait_for(rail._sync_task, timeout=3)
        assert plugin.calls == [
            "initialize",
            "prefetch",
            "tool",
            "sync",
            "prefetch",
            "sync",
        ]
    finally:
        plugin.release.set()
        if agent is not None:
            rail.uninit(agent)
            await drain_external_memory()
        shutdown_trajectory_runtime(demand="agent")
        release_observability()
        reset_state()
        shutdown_observability()
        tp.shutdown()

    reader = AsyncTrajectoryReader(path, session_scoped=True)
    for rid, root in zip(("A", "B"), roots):
        spans = [
            span
            for span in exporter.get_finished_spans()
            if span.context.trace_id == root.context.trace_id
        ]
        tools = [span for span in spans if span.name == "tool.external_memory_search"]
        assert len(tools) == int(rid == "A")
        expected = {
            "search_memory": "jiuwen.memory.attempt",
            "jiuwen.memory.sync_turn": "ack",
        }
        if tools:
            assert [
                e.attributes["count"]
                for e in tools[0].events
                if e.name.startswith("jiuwen.memory.")
            ] == [8, 3]
            expected.update(
                {"vector_search": "lookup", tools[0].name: "jiuwen.memory.filtered"}
            )
        for name, event in expected.items():
            (span,) = [item for item in spans if item.name == name]
            if name == "vector_search":
                assert span.parent == tools[0].context
            elif name in ("search_memory", "jiuwen.memory.sync_turn"):
                assert span.parent == root.context
            assert span.attributes[OJ_REQUEST_ID] == rid
            assert span.attributes[OJ_SESSION_ID] == sid
            assert span.attributes[OJ_AGENT_MODE] == mode
            if name == "jiuwen.memory.sync_turn" and rid == "A":
                assert span.end_time >= roots[1].start_time >= root.end_time
            raw = await reader.get_raw_record(
                sid, f"{span.context.trace_id:032x}", f"{span.context.span_id:016x}"
            )
            assert raw and event.encode() in raw, (rid, name, event)


@pytest.mark.asyncio
async def test_plugin_never_starts_a_root_span_without_a_recording_parent(
    monkeypatch: pytest.MonkeyPatch,
):
    """采集关闭或工具失配时，插件只执行业务，不另起一条轨迹。"""
    exporter = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setitem(globals(), "get_tracer", tp.get_tracer)
    plugin = _Provider()
    plugin.release.set()
    try:
        with trace.use_span(trace.INVALID_SPAN, end_on_exit=False):
            assert (
                await plugin.handle_tool_call(
                    "external_memory_search", {"query": "language"}
                )
                == '{"count":3}'
            )
            await plugin.sync_turn("user", "assistant")
        assert not exporter.get_finished_spans()
        assert plugin.calls == ["tool", "sync"]
        with tp.get_tracer(MEMORY_TRACER_NAME).start_as_current_span("tool") as tool:
            assert (
                await plugin.handle_tool_call(
                    "external_memory_search", {"query": "language"}
                )
                == '{"count":3}'
            )
        (vector_search,) = [
            span
            for span in exporter.get_finished_spans()
            if span.name == "vector_search"
        ]
        assert vector_search.parent == tool.context
        assert vector_search.context.trace_id == tool.context.trace_id
    finally:
        tp.shutdown()


@pytest.mark.asyncio
async def test_real_assembly_fills_plugin_child_span_request_fields(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    """真实装配入口（sync_agent_observability）也要给插件子 Span 补三个请求字段。

    统一 telemetry 只在自己装 provider 时挂 SpanRegistryProcessor；这里走真实装配
    并复用已有 provider（仅本地轨迹 + provider 复用），验证插件子 Span 不再缺字段，
    且每请求重复装配不会重复注册处理器。
    """
    sid = "real-assembly"
    mode = min(SINGLE_AGENT_CANONICAL_MODES)
    tp = TracerProvider()
    exporter = InMemorySpanExporter()
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    cfg = ObservabilityConfig(enabled=True, backend="otlp")
    plugin = _Provider()
    rail = ExternalMemoryRail(plugin)
    agent = None
    root = None
    try:
        # 复用已有 provider：SDK 运行时绑到宿主 provider 上，不新建私有 provider。
        init_observability(cfg, tracer_provider_override=tp, owns_provider=False)
        monkeypatch.setattr(
            agent_observability,
            "get_config",
            lambda: {
                "agent_observability": {
                    "enabled": True,
                    "traces_dir": str(tmp_path / "traces"),
                }
            },
        )
        agent_observability.sync_agent_observability()
        # 每个请求都会再装配一次：不得重复注册处理器。
        agent_observability.sync_agent_observability()
        registries = [
            processor
            for processor in tp._active_span_processor._span_processors
            if isinstance(
                getattr(processor, "_processor", processor), SpanRegistryProcessor
            )
        ]
        assert len(registries) == 1

        agent = DeepAgent(AgentCard(id=sid, name="test", description="Offline test"))
        agent.configure(
            DeepAgentConfig(rails=[rail], enable_task_loop=False, max_iterations=3)
        )
        agent._react_agent.set_llm(_Model())
        plugin.release.set()
        with ExitStack() as scope:
            root = open_agent_run_span(session_id=sid, request_id="A", mode=mode)
            assert root is not None
            scope.callback(close_agent_run_span, root, session_id=sid)
            await agent.invoke({"query": "check language", "conversation_id": sid})
        assert rail._sync_task is not None
        await asyncio.wait_for(rail._sync_task, timeout=3)
        assert plugin.calls == ["initialize", "prefetch", "tool", "sync"]
    finally:
        plugin.release.set()
        if agent is not None:
            rail.uninit(agent)
            await drain_external_memory()
        agent_observability.shutdown_agent_observability()
        reset_state()
        shutdown_observability()
        tp.shutdown()

    spans = [
        span
        for span in exporter.get_finished_spans()
        if root is not None and span.context.trace_id == root.context.trace_id
    ]
    (tool,) = [span for span in spans if span.name == "tool.external_memory_search"]
    (vector_search,) = [span for span in spans if span.name == "vector_search"]
    assert vector_search.parent == tool.context
    assert vector_search.context.trace_id == tool.context.trace_id
    assert [event.name for event in vector_search.events] == ["lookup"]
    assert [
        event.attributes["count"]
        for event in tool.events
        if event.name.startswith("jiuwen.memory.")
    ] == [8, 3]
    for span in (vector_search, tool):
        assert span.attributes[OJ_REQUEST_ID] == "A"
        assert span.attributes[OJ_SESSION_ID] == sid
        assert span.attributes[OJ_AGENT_MODE] == mode


@pytest.mark.asyncio
async def test_parallel_queries_and_skill_turbo_use_tool_share_matched_span():
    """同名并行查询各自归属；SkillTurbo 无调用 ID 仍激活本次工具 Span。"""
    sid = "offline-memory-parallel"
    mode = min(SINGLE_AGENT_CANONICAL_MODES)
    tp = TracerProvider()
    tp.add_span_processor(SpanRegistryProcessor(max_spans=4096, ttl_seconds=900))
    exporter = InMemorySpanExporter()
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    cfg = ObservabilityConfig(enabled=True, backend="otlp")
    plugin = _Provider()
    plugin.release.set()
    plugin.barrier_queries = {"q1", "q2"}
    rail = ExternalMemoryRail(plugin)
    init_observability(cfg, tracer_provider_override=tp, owns_provider=False)
    agent = None
    root = None
    try:
        assert acquire_observability(cfg)
        agent = DeepAgent(AgentCard(id=sid, name="test", description="Offline test"))
        agent.configure(
            DeepAgentConfig(
                rails=[rail, AgentObservabilityRail()],
                enable_task_loop=False,
                max_iterations=3,
            )
        )
        model = _Model(queries=("q1", "q2"))
        agent._react_agent.set_llm(model)
        with ExitStack() as scope:
            root = open_agent_run_span(session_id=sid, request_id="A", mode=mode)
            assert root is not None
            scope.callback(close_agent_run_span, root, session_id=sid)
            await agent.invoke({"query": "check language", "conversation_id": sid})
            assert rail._sync_task is not None
            await asyncio.wait_for(rail._sync_task, timeout=3)
            env = SkillTurboEnvironment(
                {
                    "tool_cards": list(agent.ability_manager.list()),
                    "lookup_tool_card": agent.ability_manager.get,
                    "model_client": model,
                    "skills_dir": "",
                    "skill_codes_dir": "",
                    "skill_code_import_package": "",
                }
            )
            result = await SkillTurboExecutor(env).use_tool(
                "external_memory_search", query="turbo"
            )
            assert result == {"count": 3}
        assert get_bound_root_span() is None
    finally:
        plugin.release.set()
        if agent is not None:
            rail.uninit(agent)
            await drain_external_memory()
        release_observability()
        reset_state()
        shutdown_observability()
        tp.shutdown()

    assert plugin.max_inflight == 2
    assert plugin.barrier_timeouts == 0
    assert set(plugin.entered) == {"q1", "q2", "turbo"}
    spans = [
        span
        for span in exporter.get_finished_spans()
        if root is not None and span.context.trace_id == root.context.trace_id
    ]
    tool_spans = [span for span in spans if span.name == "tool.external_memory_search"]
    assert len(tool_spans) == 3
    owners = {}
    for query in ("q1", "q2", "turbo"):
        (owner,) = [
            span
            for span in tool_spans
            if any(event.name == f"query.{query}" for event in span.events)
        ]
        owners[query] = owner
        assert json.dumps(query) in owner.attributes[GEN_AI_TOOL_CALL_ARGUMENTS]
        assert [
            event.name for event in owner.events if event.name.startswith("query.")
        ] == [f"query.{query}"]
        assert [
            event.attributes["count"]
            for event in owner.events
            if event.name.startswith("jiuwen.memory.")
        ] == [8, 3]
        (child,) = [
            span
            for span in spans
            if span.name == "vector_search" and span.attributes.get("test.query") == query
        ]
        assert child.parent == owner.context
        assert child.context.trace_id == owner.context.trace_id
        for span in (owner, child):
            assert span.attributes[OJ_REQUEST_ID] == "A"
            assert span.attributes[OJ_SESSION_ID] == sid
            assert span.attributes[OJ_AGENT_MODE] == mode
    assert len({owner.context.span_id for owner in owners.values()}) == 3
