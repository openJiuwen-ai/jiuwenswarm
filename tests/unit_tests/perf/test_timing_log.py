# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace

import pytest
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ModelCallInputs, ToolCallInputs

from jiuwenswarm.perf import collector, context, request_summary_rail, timing_log
from jiuwenswarm.perf.config import PerfSummaryConfig, load_perf_summary_config


@pytest.fixture
def timings(monkeypatch):
    cfg = PerfSummaryConfig(timing_logs_enabled=True)
    monkeypatch.setattr(timing_log, "get_perf_summary_config", lambda: cfg)
    monkeypatch.setattr(request_summary_rail, "get_perf_summary_config", lambda: cfg)
    # Exercise the supervisor's rail binding, independently of other tests' ContextVars.
    monkeypatch.setattr(request_summary_rail, "get_request_context", lambda **_: None)
    monkeypatch.setattr(collector, "append_request_summary", lambda *args, **kwargs: None)
    rows = []
    monkeypatch.setattr(timing_log.logger, "level", logging.INFO)
    monkeypatch.setattr(timing_log.logger, "handle", lambda rec: rows.append(rec.getMessage()))
    perf = collector.PerfCollector()
    monkeypatch.setattr(request_summary_rail, "get_perf_collector", lambda: perf)
    perf.begin_request(session_id="officeclaw_123", request_id="req-1", channel_id="officeclaw", mode="agent")
    rail = request_summary_rail.RequestSummaryRail(record_only=True)
    rail.bind_request_context({"request_id": "req-1", "session_id": "officeclaw_123"})
    return rows, perf, rail


def test_timing_logs_are_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("PERF_TIMING_LOGS_ENABLED", raising=False)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})
    assert not load_perf_summary_config().timing_logs_enabled
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config", lambda: {"perf": {"timing_logs": {"enabled": True}}},
    )
    assert load_perf_summary_config().timing_logs_enabled


@pytest.mark.parametrize("env_value,yaml_value,expected", [("true", False, True), ("false", True, False)])
def test_timing_env_overrides_yaml(monkeypatch, env_value, yaml_value, expected):
    monkeypatch.setenv("PERF_TIMING_LOGS_ENABLED", env_value)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config", lambda: {"perf": {"timing_logs": {"enabled": yaml_value}}},
    )
    assert load_perf_summary_config().timing_logs_enabled is expected


def test_utc_event_format_and_escaping(timings, monkeypatch):
    rows, _, _ = timings
    monkeypatch.setattr("jiuwenswarm.perf.interface_hooks.resolve_stream_request_id", lambda: "")
    monkeypatch.setattr("openjiuwen.extensions.observability.span_context.get_current_request_id", lambda: "")
    timing_log.emit_timing("request_start", channel_id="a b\nevent=fake", session_id=None)
    line, = rows
    prefix, rest = line.split(" timestamp=")
    timestamp, channel = rest.split()
    assert prefix == "[TIMING-V2] event=request_start request_id=-"
    datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%S.%fZ")
    assert channel == "channel_id=a%20b%0Aevent%3Dfake"


@pytest.mark.asyncio
async def test_session_startup_uses_log_request_when_perf_is_unbound(timings, monkeypatch):
    from openjiuwen.extensions.observability.span_context import set_current_request_id

    rows, _, _ = timings
    monkeypatch.setattr("jiuwenswarm.perf.interface_hooks.resolve_stream_request_id", lambda: "")

    async def startup(rid):
        set_current_request_id(rid)
        await asyncio.sleep(0)
        timing_log.emit_timing("checkpoint_ready", request_id="?", mode=rid)
        timing_log.emit_timing("session_pre_run_done", session_id=rid)
        timing_log.emit_timing("checkpoint_ready", request_id="explicit")

    await asyncio.gather(startup("first"), startup("second"))
    assert len(rows) == 6
    for rid in ("first", "second"):
        assert any(f"request_id={rid} " in row and f"mode={rid}" in row for row in rows)
        assert any(f"request_id={rid} " in row and f"session_id={rid}" in row for row in rows)
    assert sum("request_id=explicit " in row for row in rows) == 2


@pytest.mark.asyncio
async def test_parallel_model_joins_and_auxiliary_isolation(timings):
    from openjiuwen.core.context_engine.context.compression_scope import context_compression_operation

    rows, _, _ = timings

    async def stream(call):
        timing_log.log_session_id.set("session-" + call)
        context.set_current_llm_call(call, 1.0)
        await asyncio.sleep(0)
        timing_log.emit_timing("pre_llm", request_id="r", session_id="", turn=None)
        timing_log.emit_timing("llm_stream_start", request_id="r", span_id=call, request_purpose="chat")
        timing_log.emit_timing("llm_stream_start", request_id="r", span_id="aux", request_purpose="summary")
        with context_compression_operation("compress"):
            timing_log.emit_timing("pre_llm", request_id="r", session_id="aux")
        context.clear_current_llm_call()
        timing_log.emit_timing("llm_stream_start", request_id="r", span_id="later")

    await asyncio.gather(stream("main"), stream("child"))
    assert len(rows) == 10
    assert sum("llm_call_id=" in row for row in rows) == 4
    for call in ("main", "child"):
        linked = [row for row in rows if f"llm_call_id={call}" in row]
        assert len(linked) == 2
        assert f"session_id=session-{call}" in linked[0] and "turn=" not in linked[0]
        assert f"span_id={call}" in linked[1]


@pytest.mark.asyncio
async def test_rail_and_model_stream_share_attempt_id(timings, monkeypatch):
    from jiuwenswarm import llm_sse_patch
    from jiuwenswarm.server.runtime.agent_adapter.deep import llm_io_trace_patch as trace

    rows, _, rail = timings

    class Client:
        model_config = SimpleNamespace(model_name="stub")
        model_client_config = SimpleNamespace(api_base="https://modelarts-maas.cn/v1")

        async def invoke(self, *args, **kwargs):
            raise AssertionError("unexpected non-streaming call")

        async def stream(self, *args, **kwargs):
            yield "chunk"

    monkeypatch.setattr(llm_sse_patch, "_MAAS_SPAN_ID_PATCH_APPLIED", False)
    monkeypatch.setattr(llm_sse_patch, "_import_openai_model_client", lambda: Client)
    llm_sse_patch.apply_huawei_maas_span_id_patch()
    monkeypatch.setattr(trace, "Model", Client)
    monkeypatch.setattr(trace, "_LLM_IO_TRACE_PATCH_APPLIED", False)
    monkeypatch.setattr(trace, "log_stream_input", lambda **kw: None)
    monkeypatch.setattr(trace, "log_stream_output", lambda **kw: None)
    monkeypatch.setattr("jiuwenswarm.perf.interface_hooks.resolve_stream_request_id", lambda: "req-1")
    trace._apply_llm_io_trace_patch()
    ctx = SimpleNamespace(agent=None, retry_attempt=0, inputs=SimpleNamespace(react_iteration=3, response={}))
    await rail.before_model_call(ctx)
    try:
        assert [chunk async for chunk in Client().stream([])] == ["chunk"]
    finally:
        await rail.after_model_call(ctx)
    events = [dict(kv.split("=", 1) for kv in row.split()[1:]) for row in rows]
    assert [e["event"] for e in events] == [
        "llm_call_start", "pre_llm", "llm_stream_start", "llm_first_chunk", "llm_stream_end", "llm_call_end",
    ]
    assert {e["request_id"] for e in events} == {"req-1"}
    assert {events[i]["llm_call_id"] for i in (0, 1, 2, 5)} == {events[0]["llm_call_id"]}
    assert events[2]["span_id"] == events[3]["span_id"] == events[4]["span_id"] != "-"


@pytest.mark.asyncio
async def test_model_retry_logs_each_attempt_remaining_in_same_iteration(timings, monkeypatch):
    rows, perf, rail = timings
    monkeypatch.setattr(request_summary_rail.time, "monotonic_ns", lambda: 1000)
    ctx = SimpleNamespace(
        agent=None, retry_attempt=0, context_usage_request_id="call-1",
        inputs=SimpleNamespace(react_iteration=3, response={
            "input_tokens": 12, "output_tokens": 8, "cache_read_tokens": 4, "reasoning_tokens": 2,
        }),
    )
    await rail.before_model_call(ctx)
    ctx.exception = RuntimeError("model details must not leak")
    await rail.on_model_exception(ctx)
    await rail.after_model_call(ctx)
    ctx.retry_attempt = 1
    ctx.exception = None
    await rail.before_model_call(ctx)
    call_id, _ = request_summary_rail.get_current_llm_call()
    perf.record_llm_stream_timing(
        "req-1", ttft_ms=19.3, total_ms=25.0, chunk_count=3, status="ok",
    )
    await rail.after_model_call(ctx)
    assert "must not leak" not in str(rows)
    assert [row.split()[1] for row in rows] == ["event=llm_call_start", "event=llm_call_end"] * 2
    assert all("turn=3" in row and "request_id=req-1" in row for row in rows)
    assert "retry_attempt=0" in rows[1] and "status=error" in rows[1]
    assert "retry_attempt=1" in rows[3] and "status=ok" in rows[3]
    assert "context_usage_request_id=call-1" in rows[3]
    assert f"llm_call_id={call_id}" in rows[2] and f"llm_call_id={call_id}" in rows[3]
    assert "input_tokens=12 output_tokens=8 cache_read_tokens=4 reasoning_tokens=2" in rows[3]
    assert "duration_ms" not in str(rows)


@pytest.mark.asyncio
async def test_model_callbacks_stay_paired_on_force_finish(timings):
    rows, _, rail = timings
    ctx = AgentCallbackContext(agent=None, inputs=ModelCallInputs())
    ctx.request_force_finish({})
    await rail.before_model_call(ctx)
    ctx.consume_force_finish()
    await rail.after_model_call(ctx)

    events = [dict(kv.split("=", 1) for kv in row.split()[1:]) for row in rows]
    assert [e["event"] for e in events] == ["llm_call_start", "llm_call_end"]
    assert events[0]["llm_call_id"] == events[1]["llm_call_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["legacy_skip", "tool_skip", "force_finish"])
async def test_tool_callbacks_stay_paired_when_execution_is_skipped(timings, reason):
    rows, _, rail = timings
    call = SimpleNamespace(id="t1", name="write_file", arguments={})
    ctx = AgentCallbackContext(agent=None, inputs=ToolCallInputs(tool_call=call))
    if reason == "legacy_skip":
        ctx.extra["_skip_tool"] = True
    elif reason == "tool_skip":
        ctx.mark_tool_skipped()
    else:
        ctx.request_force_finish({})
    await rail.before_tool_call(ctx)
    ctx.extra.pop("_skip_tool", None)
    ctx.consume_tool_skip()
    ctx.consume_force_finish()
    await rail.after_tool_call(ctx)

    assert [row.split()[1] for row in rows] == ["event=tool_call_start", "event=tool_call_end"]
    assert all("tool_call_id=t1" in row for row in rows)


@pytest.mark.asyncio
async def test_parallel_tools_do_not_fabricate_an_end_on_cancellation(timings):
    rows, perf, rail = timings

    def tool(call_id, retry_attempt=0, iteration=2):
        call = SimpleNamespace(id=call_id, name="memory", arguments={"mode": "search", "query": "private-query"})
        inputs = SimpleNamespace(tool_call=call, tool_result="private-result", react_iteration=iteration)
        return SimpleNamespace(inputs=inputs, extra={}, retry_attempt=retry_attempt)

    await asyncio.gather(rail.before_tool_call(tool("t1")), rail.before_tool_call(tool("t2")))
    await rail.after_tool_call(tool("t2"))
    perf.finalize_request("req-1", status="cancelled")
    assert [row.split()[1] for row in rows] == [
        "event=tool_call_start", "event=tool_call_start", "event=tool_call_end",
    ]
    assert "tool_call_id=t2" in rows[-1] and "status=ok" in rows[-1]
    assert "private-" not in str(rows)


@pytest.mark.asyncio
async def test_parallel_tools_without_call_ids_have_independent_timings(timings):
    rows, perf, rail = timings
    shared_extra = {}

    def tool():
        call = SimpleNamespace(id="", name="tool", arguments={})
        inputs = SimpleNamespace(tool_call=call, tool_result="ok", react_iteration=2)
        return SimpleNamespace(inputs=inputs, extra=shared_extra, retry_attempt=0)

    running, cancelled = tool(), tool()
    await rail.before_tool_call(running)
    await rail.before_tool_call(cancelled)
    await rail.after_tool_call(running)
    perf.finalize_request("req-1", status="cancelled")

    assert len(rows) == 3
    assert "event=tool_call_end" in rows[-1]
    assert all("tool_call_id=" not in row for row in rows)


def test_disabled_or_failing_logger_cannot_break_call(timings, monkeypatch):
    rows, _, _ = timings
    monkeypatch.setattr(timing_log, "get_perf_summary_config", PerfSummaryConfig)
    timing_log.emit_timing("request_start", request_id="r")
    assert rows == []
    monkeypatch.setattr(timing_log, "get_perf_summary_config", lambda: PerfSummaryConfig(timing_logs_enabled=True))

    def raise_from_logger(_):
        raise RuntimeError("logger unavailable")

    monkeypatch.setattr(timing_log.logger, "handle", raise_from_logger)
    timing_log.emit_timing("request_start", request_id="r")
