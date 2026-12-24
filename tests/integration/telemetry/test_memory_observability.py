# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Offline integration. Only the model and memory service are local fixtures."""

import asyncio
import json
from contextlib import asynccontextmanager, contextmanager
from unittest.mock import patch

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, AssistantMessageChunk
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.runner import Runner
from openjiuwen.core.runner.callback.events import LLMCallEvents
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.extensions.observability import span_context
from openjiuwen.extensions.observability.config import ObservabilityConfig
from openjiuwen.extensions.observability.semconv import (
    GEN_AI_OPERATION_NAME,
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
    get_bound_root_span,
    get_current_tool_span,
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
from openjiuwen.harness.rails.memory.external_memory_rail import ExternalMemoryRail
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

pytestmark = pytest.mark.skipif(
    not hasattr(span_context, "MEMORY_TRACER_NAME"),
    reason="需要 agent-core !4656 提供的记忆追踪能力（MEMORY_TRACER_NAME）",
)

_MODE = min(SINGLE_AGENT_CANONICAL_MODES)
_REQUEST_KEYS = (OJ_REQUEST_ID, OJ_SESSION_ID, OJ_AGENT_MODE)


@contextmanager
def _telemetry(registry=False):
    tp = TracerProvider()
    if registry:
        tp.add_span_processor(SpanRegistryProcessor(max_spans=4096, ttl_seconds=900))
    exporter = InMemorySpanExporter()
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    cfg = ObservabilityConfig(enabled=True, backend="otlp")
    init_observability(cfg, tracer_provider_override=tp, owns_provider=False)
    try:
        if registry:
            assert acquire_observability(cfg)
        yield tp, exporter
    finally:
        if registry:
            release_observability()
        reset_state()
        shutdown_observability()
        tp.shutdown()


@contextmanager
def _root(sid, rid):
    root = open_agent_run_span(session_id=sid, request_id=rid, mode=_MODE)
    assert root is not None
    try:
        yield root
    finally:
        close_agent_run_span(root, session_id=sid)


@asynccontextmanager
async def _agent(sid, plugin, model, *, observe=False):
    agent = DeepAgent(AgentCard(id=sid, name="test", description="Offline test"))
    rail = ExternalMemoryRail(plugin)
    rails = [rail, AgentObservabilityRail()] if observe else [rail]
    agent.configure(DeepAgentConfig(rails=rails, enable_task_loop=False, max_iterations=3))
    agent._react_agent.set_llm(model)
    try:
        yield agent, rail
    finally:
        plugin.release.set()
        if rail._sync_task is not None and not rail._sync_task.done():
            await asyncio.wait_for(rail._sync_task, timeout=3)
        # Synchronous uninit waits for shutdown, so keep it off the event loop.
        await asyncio.to_thread(rail.uninit, agent)


def _spans_for(exporter, root):
    return [span for span in exporter.get_finished_spans() if span.context.trace_id == root.context.trace_id]


def _assert_request(span, rid, sid):
    assert tuple(span.attributes[key] for key in _REQUEST_KEYS) == (rid, sid, _MODE)


def _assert_recall(span):
    events = [(e.name, e.attributes["count"]) for e in span.events if e.name.startswith("jiuwen.memory.")]
    assert events == [("jiuwen.memory.recall", 8), ("jiuwen.memory.filtered", 3)]


class _Provider:
    """插件只用原生 OpenTelemetry 写业务结果，不接收任何上报对象。"""

    name = "fixture"

    def __init__(self, barrier_queries=()):
        self.calls = []
        self.release = asyncio.Event()
        self.barrier_queries = barrier_queries
        self.barrier = asyncio.Barrier(len(barrier_queries)) if barrier_queries else None

    async def initialize(self, **config):
        self.calls.append("initialize")

    def get_tool_schemas(self):
        return [{
            "name": "external_memory_search",
            "description": "Search memory",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
        }]

    def system_prompt_block(self):
        return "Use external_memory_search for saved preferences."

    async def prefetch(self, query, **kwargs):
        self.calls.append("prefetch")
        trace.get_current_span().add_event("jiuwen.memory.prefetch.result")
        return ""

    async def handle_tool_call(self, tool_name, args):
        self.calls.append("tool")
        query = args["query"]
        if query in self.barrier_queries:
            # Both calls must reach the plugin together before either can write an event.
            await asyncio.wait_for(self.barrier.wait(), timeout=3)
        root = get_bound_root_span()
        tool = get_current_tool_span()
        assert root is not None and tool is not None
        for key in _REQUEST_KEYS:
            if not tool.attributes.get(key) and root.attributes.get(key):
                tool.set_attribute(key, root.attributes[key])
        request_attrs = {key: tool.attributes[key] for key in _REQUEST_KEYS if tool.attributes.get(key)}
        with get_tracer(span_context.MEMORY_TRACER_NAME).start_as_current_span(
            "vector_search",
            context=trace.set_span_in_context(tool),
            attributes=request_attrs,
            record_exception=False,
            set_status_on_exception=False,
        ) as child:
            child.set_attribute("test.query", query)
            child.add_event("lookup")
        tool.add_event(f"query.{query}")
        tool.add_event("jiuwen.memory.recall", {"count": 8})
        tool.add_event("jiuwen.memory.filtered", {"count": 3})
        return '{"count":3}'

    async def sync_turn(self, *args, **kwargs):
        await self.release.wait()
        self.calls.append("sync")
        trace.get_current_span().add_event("ack", {"count": 1})

    async def shutdown(self):
        pass

    def is_available(self):
        return True


class _Model:
    def __init__(self, queries=("language",)):
        self.queries = tuple(queries)
        self.searched = False

    async def stream(self, **kwargs):
        reply = await self.invoke(**kwargs)
        yield AssistantMessageChunk(content=reply.content, tool_calls=reply.tool_calls)

    async def invoke(self, model=None, messages=None, tools=None, **kwargs):
        framework = Runner.callback_framework
        await framework.trigger(LLMCallEvents.LLM_INVOKE_INPUT, model="local", messages=messages)
        if self.searched:
            result = AssistantMessage(content="done")
        else:
            self.searched = True
            calls = [
                ToolCall(
                    id=f"lookup-{index}",
                    type="function",
                    name="external_memory_search",
                    arguments=json.dumps({"query": query}, separators=(",", ":")),
                )
                for index, query in enumerate(self.queries)
            ]
            result = AssistantMessage(content="", tool_calls=calls)
        await framework.trigger(LLMCallEvents.LLM_INVOKE_OUTPUT, result=result)
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_real_agent_search_and_late_sync_are_queryable_by_request(tmp_path, stream):
    sid = f"offline-memory-{stream}"
    path = tmp_path / "trajectory.db"
    settings = TrajectoryStoreSettings(
        enabled=True, database_path=path, retention_days=7, queue_size=512,
        batch_size=10, flush_interval_ms=10, poll_interval_ms=100,
    )
    plugin = _Provider()
    roots = []
    with _telemetry(registry=True) as (_, exporter):
        sync_trajectory_runtime(settings, demand="agent")
        try:
            # Exercise both the fallback Tool callback and the authoritative Ability rail.
            async with _agent(sid, plugin, _Model(), observe=stream) as (agent, rail):
                for rid in ("A", "B"):
                    with _root(sid, rid) as root:
                        roots.append(root)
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
                assert plugin.calls == ["initialize", "prefetch", "tool", "sync", "prefetch", "sync"]
        finally:
            shutdown_trajectory_runtime(demand="agent")

    reader = AsyncTrajectoryReader(path, session_scoped=True)
    for rid, root in zip(("A", "B"), roots):
        spans = _spans_for(exporter, root)
        tools = [span for span in spans if span.name == "tool.external_memory_search"]
        assert len(tools) == int(rid == "A")
        (prefetch,) = [s for s in spans if s.name in ("jiuwen.memory.prefetch", "search_memory")]
        assert prefetch.attributes[GEN_AI_OPERATION_NAME] == "search_memory"
        expected = {prefetch.name: "jiuwen.memory.prefetch.result", "jiuwen.memory.sync_turn": "ack"}
        if tools:
            _assert_recall(tools[0])
            expected.update({"vector_search": "lookup", tools[0].name: "jiuwen.memory.filtered"})
        for name, event in expected.items():
            (span,) = [item for item in spans if item.name == name]
            if name == "vector_search":
                assert span.parent == tools[0].context
            elif name in (prefetch.name, "jiuwen.memory.sync_turn"):
                assert span.parent == root.context
            _assert_request(span, rid, sid)
            if name == "jiuwen.memory.sync_turn" and rid == "A":
                assert span.end_time >= roots[1].start_time >= root.end_time
            raw = await reader.get_raw_record(sid, f"{span.context.trace_id:032x}", f"{span.context.span_id:016x}")
            assert raw and event.encode() in raw, (rid, name, event)


@pytest.mark.asyncio
async def test_real_assembly_plugin_child_span_fields_without_extra_processor(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    """重复装配复用宿主处理器，子 Span 继承请求字段且不复制工具参数。"""
    sid = "real-assembly"
    plugin = _Provider()
    plugin.release.set()
    monkeypatch.setattr(
        agent_observability, "get_config",
        lambda: {"agent_observability": {"enabled": True, "traces_dir": str(tmp_path / "traces")}},
    )
    with _telemetry() as (host, exporter):
        try:
            agent_observability.sync_agent_observability()
            with patch.object(host, "add_span_processor", wraps=host.add_span_processor) as add_processor:
                agent_observability.sync_agent_observability()
                add_processor.assert_not_called()
            async with _agent(sid, plugin, _Model()) as (agent, rail):
                with _root(sid, "A") as root:
                    await agent.invoke({"query": "check language", "conversation_id": sid})
                await asyncio.wait_for(rail._sync_task, timeout=3)
                assert plugin.calls == ["initialize", "prefetch", "tool", "sync"]
        finally:
            agent_observability.shutdown_agent_observability()

    spans = _spans_for(exporter, root)
    (tool,) = [span for span in spans if span.name == "tool.external_memory_search"]
    (vector_search,) = [span for span in spans if span.name == "vector_search"]
    assert vector_search.parent == tool.context
    assert vector_search.context.trace_id == tool.context.trace_id
    assert GEN_AI_TOOL_CALL_ARGUMENTS in tool.attributes
    assert GEN_AI_TOOL_CALL_ARGUMENTS not in vector_search.attributes
    _assert_request(tool, "A", sid)
    _assert_request(vector_search, "A", sid)
    assert [event.name for event in vector_search.events] == ["lookup"]
    _assert_recall(tool)


@pytest.mark.asyncio
async def test_parallel_queries_and_skill_turbo_use_tool_share_matched_span():
    """同名并行查询各自归属；SkillTurbo 无调用 ID 仍能找到本次工具 Span。"""
    sid = "offline-memory-parallel"
    plugin = _Provider(barrier_queries=("q1", "q2"))
    plugin.release.set()
    model = _Model(queries=("q1", "q2"))
    with _telemetry(registry=True) as (_, exporter):
        async with _agent(sid, plugin, model, observe=True) as (agent, rail):
            with _root(sid, "A") as root:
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
                result = await SkillTurboExecutor(env).use_tool("external_memory_search", query="turbo")
                assert result == {"count": 3}
            assert get_bound_root_span() is None

    spans = _spans_for(exporter, root)
    tool_spans = [span for span in spans if span.name == "tool.external_memory_search"]
    assert len(tool_spans) == 3
    owner_ids = set()
    for query in ("q1", "q2", "turbo"):
        (owner,) = [
            span for span in tool_spans
            if any(event.name == f"query.{query}" for event in span.events)
        ]
        owner_ids.add(owner.context.span_id)
        assert json.dumps(query) in owner.attributes[GEN_AI_TOOL_CALL_ARGUMENTS]
        assert [event.name for event in owner.events if event.name.startswith("query.")] == [f"query.{query}"]
        _assert_recall(owner)
        (child,) = [
            span for span in spans
            if span.name == "vector_search" and span.attributes.get("test.query") == query
        ]
        assert child.parent == owner.context
        assert child.context.trace_id == owner.context.trace_id
        for span in (owner, child):
            _assert_request(span, "A", sid)
    assert len(owner_ids) == 3
