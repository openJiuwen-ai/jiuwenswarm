# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Offline integration. Only the model and memory service are local fixtures."""

import asyncio
from contextlib import ExitStack

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, AssistantMessageChunk
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.runner import Runner
from openjiuwen.core.runner.callback.events import LLMCallEvents
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.extensions.observability.config import ObservabilityConfig
from openjiuwen.extensions.observability.request_context import current_request
from openjiuwen.extensions.observability.semconv import (
    OJ_AGENT_MODE,
    OJ_REQUEST_ID,
    OJ_SESSION_ID,
)
from openjiuwen.extensions.observability.setup import (
    init_observability,
    shutdown_observability,
)
from openjiuwen.extensions.observability.span_context import reset_state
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
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from jiuwenswarm.common.mode_matrix import SINGLE_AGENT_CANONICAL_MODES
from jiuwenswarm.observability.config import TrajectoryStoreSettings
from jiuwenswarm.observability.runtime import (
    shutdown_trajectory_runtime,
    sync_trajectory_runtime,
)
from jiuwenswarm.observability.store import AsyncTrajectoryReader
from jiuwenswarm.telemetry.recorder import TraceRecorder
from jiuwenswarm.telemetry.request_context import bind_run_request
from jiuwenswarm.telemetry.span_registry import SpanRegistryProcessor


class _Provider:
    supports_memory_observability = True
    name = "fixture"

    def __init__(self):
        self.calls = []
        self.release = asyncio.Event()

    async def initialize(self, *, recorder, **config):
        self.recorder = recorder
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
        with self.recorder.start_span("vector_search"):
            self.recorder.add_event("lookup")
        self.recorder.add_event("jiuwen.memory.recall", {"count": 8})
        self.recorder.add_event("jiuwen.memory.filtered", {"count": 3})
        return '{"count":3}'

    async def sync_turn(self, *args, **kwargs):
        await self.release.wait()
        self.calls.append("sync")
        self.recorder.add_event("ack", {"count": 1})

    async def shutdown(self):
        pass

    def is_available(self):
        return True


class _Model:
    def __init__(self):
        self.search = True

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
                        id="lookup",
                        type="function",
                        name="external_memory_search",
                        arguments='{"query":"language"}',
                    )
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
    rail = ExternalMemoryRail(plugin, recorder=TraceRecorder())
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
                bind_run_request(scope, root)
                if rid == "B":
                    plugin.release.set()
                    await asyncio.wait_for(rail._sync_task, timeout=3)
                inputs = {"query": "check language", "conversation_id": sid}
                if stream:
                    assert [chunk async for chunk in agent.stream(inputs)]
                else:
                    await agent.invoke(inputs)
                assert rail._sync_task is not None
            assert current_request() is None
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
