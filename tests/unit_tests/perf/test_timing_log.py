# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.utils import JsonUserVisibleFormatter
from jiuwenswarm.perf import collector, request_summary_rail, timing_log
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
    formatter = JsonUserVisibleFormatter()
    monkeypatch.setattr(timing_log.logger, "handle", lambda rec: rows.append(json.loads(formatter.format(rec))))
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


def test_collector_fields_take_precedence_over_call_metadata(timings, monkeypatch):
    rows, perf, _ = timings
    monkeypatch.setattr(collector.time, "monotonic", lambda: 2.0)

    perf.begin_call_timing(
        "req-1", "agent.model.call", "llm-1", 1.75, model="test-model",
        duration_ms=999, status="error", sid="unexpected", mode="unexpected",
        trace_id="unexpected", ttft_ms=999, timing_end="unexpected",
    )
    perf.finish_call_timing("req-1", "agent.model.call", "llm-1", "ok")

    row, = rows
    assert row["event"] == "agent.model.call"
    assert row["duration_ms"] == 250.0
    assert row["status"] == "ok"
    assert row["rid"] == "req-1"
    assert row["sid"] == "officeclaw_123"
    assert row["mode"] == "agent"
    assert row["model"] == "test-model"
    assert row.get("trace_id") != "unexpected"
    assert "ttft_ms" not in row
    assert "timing_end" not in row


@pytest.mark.asyncio
async def test_model_retry_logs_each_attempt_remaining_in_same_iteration(timings, monkeypatch):
    rows, perf, rail = timings
    monkeypatch.setattr(request_summary_rail.time, "monotonic_ns", lambda: 1000)
    ctx = SimpleNamespace(agent=None, inputs=SimpleNamespace(react_iteration=3), retry_attempt=0)
    await rail.before_model_call(ctx)
    ctx.exception = RuntimeError("model details must not leak")
    await rail.on_model_exception(ctx)
    await rail.after_model_call(ctx)
    ctx.retry_attempt = 1
    ctx.exception = None
    await rail.before_model_call(ctx)
    call_id, _ = request_summary_rail.get_current_llm_call()
    perf.record_llm_stream_timing(
        "req-1", ttft_ms=19.3, total_ms=25.0, chunk_count=3, status="ok", call_id=call_id,
    )
    await rail.after_model_call(ctx)
    assert [(row["iteration"], row["attempt"], row["status"]) for row in rows] == [
        (3, 1, "error"), (3, 2, "ok"),
    ]
    assert rows[0]["llm_call_id"] != rows[1]["llm_call_id"]
    assert rows[1]["ttft_ms"] == 19.3
    assert "ttft_ms" not in rows[0]
    assert "must not leak" not in str(rows)


@pytest.mark.asyncio
async def test_parallel_tools_retry_and_request_end(timings):
    rows, perf, rail = timings

    def tool(call_id, retry_attempt=0, iteration=2):
        call = SimpleNamespace(id=call_id, name="memory", arguments={"mode": "search", "query": "private-query"})
        inputs = SimpleNamespace(tool_call=call, tool_result="private-result", react_iteration=iteration)
        return SimpleNamespace(inputs=inputs, extra={}, retry_attempt=retry_attempt)

    async def fails_then_retries():
        first = tool("t1")
        retry = tool("t1", retry_attempt=1)
        await rail.before_tool_call(first)
        await asyncio.sleep(0)
        await rail.on_tool_exception(tool("t1"))
        await rail.after_tool_call(tool("t1"))
        await rail.before_tool_call(retry)
        await rail.after_tool_call(tool("t1", retry_attempt=1))

    await asyncio.gather(fails_then_retries(), rail.before_tool_call(tool("t1", iteration=3)))
    perf.finalize_request("req-1", status="cancelled")
    perf.finalize_request("req-1", status="cancelled")
    assert [(row["tool_call_id"], row["iteration"], row["attempt"], row["status"]) for row in rows] == [
        ("t1", 2, 1, "error"), ("t1", 2, 2, "ok"), ("t1", 3, 1, "cancelled"),
    ]
    assert rows[-1]["timing_end"] == "request_end"
    assert all(row["tool_category"] == "memory_recall" for row in rows)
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

    assert [row["status"] for row in rows] == ["ok", "cancelled"]
    assert rows[0]["tool_call_id"] != rows[1]["tool_call_id"]


def test_disabled_or_failing_logger_cannot_break_call(timings, monkeypatch):
    rows, _, _ = timings
    monkeypatch.setattr(timing_log, "get_perf_summary_config", PerfSummaryConfig)
    timing_log.emit_timing("agent.process.startup", 32.0, status="ok")
    assert rows == []
    monkeypatch.setattr(timing_log, "get_perf_summary_config", lambda: PerfSummaryConfig(timing_logs_enabled=True))

    def raise_from_logger(_):
        raise RuntimeError("logger unavailable")

    monkeypatch.setattr(timing_log.logger, "handle", raise_from_logger)
    timing_log.emit_timing("agent.process.startup", 32.0, status="ok")
