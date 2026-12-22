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
    GEN_AI_TOOL_NAME,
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
    get_current_request_id,
    get_current_tool_span,
    push_tool_span,
    reset_state,
    set_root_span,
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
from opentelemetry.context import Context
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


async def _uninit_rail(rail, agent):
    # The synchronous uninit waits for shutdown, so keep it off the test event loop.
    if rail._sync_task is not None and not rail._sync_task.done():
        await asyncio.wait_for(rail._sync_task, timeout=3)
    await asyncio.to_thread(rail.uninit, agent)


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
        with suppress(Exception):
            trace.get_current_span().add_event("jiuwen.memory.prefetch.result")
        return ""

    @staticmethod
    def _tool_span(tool_name):
        with suppress(Exception):
            root = get_bound_root_span()
            tool = get_current_tool_span()
            if root is None or tool is None or not tool.is_recording():
                return None
            attrs = tool.attributes
            root_attrs = root.attributes
            request_attrs = {
                OJ_REQUEST_ID: root_attrs.get(OJ_REQUEST_ID)
                or get_current_request_id(),
                OJ_SESSION_ID: root_attrs.get(OJ_SESSION_ID, ""),
                OJ_AGENT_MODE: root_attrs.get(OJ_AGENT_MODE, ""),
            }
            if (
                tool.get_span_context().trace_id
                != root.get_span_context().trace_id
                or attrs.get(GEN_AI_TOOL_NAME) != tool_name
                or (
                    attrs.get(OJ_REQUEST_ID)
                    and attrs[OJ_REQUEST_ID] != request_attrs[OJ_REQUEST_ID]
                )
            ):
                return None
            for key, value in request_attrs.items():
                if value and not attrs.get(key):
                    tool.set_attribute(key, value)
            return tool
        return None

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
        tool = self._tool_span(tool_name)
        with ExitStack() as scopes:
            child = None
            if tool is not None:
                with suppress(Exception):
                    child = scopes.enter_context(
                        get_tracer(MEMORY_TRACER_NAME).start_as_current_span(
                            "vector_search",
                            context=trace.set_span_in_context(tool),
                            attributes={
                                key: tool.attributes[key]
                                for key in (OJ_REQUEST_ID, OJ_SESSION_ID, OJ_AGENT_MODE)
                                if tool.attributes.get(key)
                            },
                            record_exception=False,
                            set_status_on_exception=False,
                        )
                    )
            if child is not None:
                with suppress(Exception):
                    child.set_attribute("test.query", query)
                    child.add_event("lookup")
        if tool is not None:
            with suppress(Exception):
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
            await _uninit_rail(rail, agent)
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
            "search_memory": "jiuwen.memory.prefetch.result",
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
        legacy_events = {
            "jiuwen.memory.attempt",
            "jiuwen.memory.prefetch.wait",
            "jiuwen.memory.sync.scheduled",
        }
        (prefetch_span,) = [item for item in spans if item.name == "search_memory"]
        assert [event.name for event in prefetch_span.events] == [
            "jiuwen.memory.prefetch.result"
        ]
        (sync_span,) = [
            item for item in spans if item.name == "jiuwen.memory.sync_turn"
        ]
        for span in (prefetch_span, sync_span, root):
            assert legacy_events.isdisjoint(event.name for event in span.events)
            assert "jiuwen.memory.operation_id" not in span.attributes
            assert "jiuwen.memory.outcome" not in span.attributes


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
    finally:
        tp.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["no_tool", "no_root", "wrong_name", "cross_trace", "request_conflict", "ended", "read_error"],
)
async def test_plugin_ignores_unbound_or_mismatched_tool_span(
    case, monkeypatch: pytest.MonkeyPatch
):
    exporter = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = tp.get_tracer("test")
    monkeypatch.setitem(globals(), "get_tracer", tp.get_tracer)
    plugin = _Provider()
    plugin.release.set()
    tool_name = "external_memory_search"
    tool_span_name = f"tool.{tool_name}"
    try:
        reset_state()
        with ExitStack() as scope:
            root = tracer.start_span(
                "root", attributes={OJ_REQUEST_ID: "A", OJ_SESSION_ID: "sid", OJ_AGENT_MODE: "mode"}
            )
            scope.callback(root.end)
            if case != "no_root":
                set_root_span(root, session_id="sid")
            tool = None
            if case != "no_tool":
                attrs = {GEN_AI_TOOL_NAME: tool_name}
                if case == "wrong_name":
                    attrs[GEN_AI_TOOL_NAME] = "other_tool"
                elif case == "request_conflict":
                    attrs[OJ_REQUEST_ID] = "B"
                parent = Context() if case == "cross_trace" else trace.set_span_in_context(root)
                tool = tracer.start_span(tool_span_name, context=parent, attributes=attrs)
                push_tool_span("other_tool" if case == "wrong_name" else tool_name, tool)
                if case == "ended":
                    tool.end()
                else:
                    scope.callback(tool.end)
            if case == "read_error":
                def _raise_read_error():
                    raise RuntimeError("read error")

                monkeypatch.setitem(globals(), "get_current_tool_span", _raise_read_error)
            with tracer.start_as_current_span("outer"):
                result = await plugin.handle_tool_call(
                    "external_memory_search", {"query": "language"}
                )
        assert result == '{"count":3}'
        assert plugin.calls == ["tool"]
        assert plugin.entered == ["language"]
        finished = exporter.get_finished_spans()
        expected = {"root", "outer"} | ({tool_span_name} if tool else set())
        assert len(finished) == len(expected)
        assert {span.name for span in finished} == expected
        assert all(not span.events for span in finished)
    finally:
        reset_state()
        tp.shutdown()


@pytest.mark.asyncio
async def test_real_assembly_plugin_child_span_fields_without_extra_processor(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    """真实装配入口不额外补挂处理器，插件子 Span 仍从工具父级带齐三个请求字段。

    统一 telemetry 自己装 provider 时保留原有 SpanRegistryProcessor；这里复用宿主
    provider 且不预装、不新建 SpanRegistryProcessor，验证插件显式从直接父级传递字段，
    不会把工具参数等父级属性全部复制给子 Span。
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
        # 每个请求都会再装配一次：无额外处理器补挂也不影响插件字段。
        agent_observability.sync_agent_observability()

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
            await _uninit_rail(rail, agent)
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
    assert GEN_AI_TOOL_CALL_ARGUMENTS in tool.attributes
    assert GEN_AI_TOOL_CALL_ARGUMENTS not in vector_search.attributes
    for key in (OJ_REQUEST_ID, OJ_SESSION_ID, OJ_AGENT_MODE):
        assert vector_search.attributes[key] == tool.attributes[key]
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
    """同名并行查询各自归属；SkillTurbo 无调用 ID 仍能找到本次工具 Span。"""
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
            await _uninit_rail(rail, agent)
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
