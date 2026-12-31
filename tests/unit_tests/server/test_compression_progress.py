# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for real-time streaming context compression progress."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from openjiuwen.core.context_engine.context.compression_scope import (
    context_compression_operation,
)

from jiuwenswarm.server.runtime.session.compression_progress import (
    CompressionProgressBridge,
    DEFAULT_EXPECTED_COMPRESSION_CHARS,
    compute_summarizing_percent,
    count_stream_chunk_chars,
    enrich_compression_state_payload,
    resolve_expected_compression_chars,
)


class _FakeSession:
    def __init__(self) -> None:
        self.frames: list[Any] = []

    async def write_stream(self, output: Any) -> None:
        self.frames.append(output)


class _FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_count_stream_chunk_chars_covers_content_blocks_and_reasoning() -> None:
    assert count_stream_chunk_chars(None) == 0
    assert count_stream_chunk_chars(SimpleNamespace(content="hello", reasoning_content="")) == 5
    assert count_stream_chunk_chars(SimpleNamespace(content="", reasoning_content="thinking...")) == 11
    assert (
        count_stream_chunk_chars(
            SimpleNamespace(
                content=["ab", {"text": "cde"}, {"thinking": "fg"}],
                reasoning_content="hi",
            )
        )
        == 9
    )
    assert count_stream_chunk_chars({"content": "xyz", "reasoning_content": "1234"}) == 7


def test_compute_summarizing_percent_is_monotonic_and_capped() -> None:
    expected = 3000
    assert compute_summarizing_percent(0, expected) == 15
    mid = compute_summarizing_percent(1500, expected)
    assert 50 <= mid <= 56
    at_target = compute_summarizing_percent(3000, expected)
    assert at_target == 92
    over_1 = compute_summarizing_percent(6000, expected)
    over_2 = compute_summarizing_percent(30000, expected)
    assert at_target <= over_1 <= over_2 <= 95
    assert over_2 < 100


def test_resolve_expected_compression_chars_respects_override_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWEN_COMPRESSION_EXPECTED_CHARS", raising=False)
    assert resolve_expected_compression_chars() == DEFAULT_EXPECTED_COMPRESSION_CHARS
    assert resolve_expected_compression_chars(4500) == 4500
    assert resolve_expected_compression_chars(50) == 200
    monkeypatch.setenv("JIUWEN_COMPRESSION_EXPECTED_CHARS", "5000")
    assert resolve_expected_compression_chars() == 5000
    monkeypatch.setenv("JIUWEN_COMPRESSION_EXPECTED_CHARS", "invalid")
    assert resolve_expected_compression_chars() == DEFAULT_EXPECTED_COMPRESSION_CHARS


def test_enrich_compression_state_payload_adds_progress_and_preserves_existing() -> None:
    started = enrich_compression_state_payload({
        "operation_id": "op-1",
        "status": "started",
        "phase": "get_context_window",
        "processor": "DialogueCompressor",
        "before": {"messages": 42, "tokens": 120_000, "context_percent": 82},
    })
    assert started["event_type"] == "context.compression_state"
    assert started["progress"]["stage"] == "summarizing"
    assert started["progress"]["percent"] == 15
    assert started["progress"]["target_tokens"] == 120_000
    assert started["progress"]["target_messages"] == 42

    completed = enrich_compression_state_payload({
        "operation_id": "op-1",
        "status": "completed",
        "phase": "active_compress",
        "processor": "RoundLevelCompressor",
    })
    assert completed["progress"]["stage"] == "completed"
    assert completed["progress"]["percent"] == 100
    assert completed["progress"]["estimated"] is False

    existing = {"status": "running", "progress": {"stage": "summarizing", "percent": 66}}
    assert enrich_compression_state_payload(existing)["progress"]["percent"] == 66

    failed = enrich_compression_state_payload({"status": "failed", "error": "boom"})
    assert "progress" not in failed


@pytest.mark.asyncio
async def test_bridge_streams_auto_compression_progress_and_ignores_normal_llm_calls() -> None:
    clock = _FakeClock()
    bridge = CompressionProgressBridge(
        expected_chars=1000,
        throttle_chars=100,
        throttle_interval_seconds=0.25,
        clock=clock,
    )
    session = _FakeSession()

    # Outside a compression scope: normal chat LLM chunks must be ignored.
    await bridge.on_llm_stream_output(result=SimpleNamespace(content="normal chat reply"))
    assert session.frames == []

    await bridge.on_context_compression_state(
        session_ref=session,
        session_id="sess-auto",
        state={
            "operation_id": "op-auto-1",
            "status": "started",
            "phase": "get_context_window",
            "processor": "DialogueCompressor",
            "before": {"messages": 30, "tokens": 80_000, "context_percent": 81},
            "context_max": 100_000,
            "summary": "Compressing 30 messages, ~80k tokens",
        },
    )

    with context_compression_operation("op-auto-1"):
        # First chunk emits immediately (TTFT responsiveness), even via reasoning_content.
        await bridge.on_llm_stream_output(
            result=SimpleNamespace(content="", reasoning_content="r" * 40),
        )
        assert len(session.frames) == 1
        first = session.frames[0].payload
        assert first["status"] == "running"
        assert first["operation_id"] == "op-auto-1"
        assert first["progress"]["generated_chars"] == 40
        assert first["progress"]["estimated"] is False
        assert first["progress"]["percent"] >= 15

        # Small chunk within throttle window does not emit.
        clock.advance(0.05)
        await bridge.on_llm_stream_output(
            result=SimpleNamespace(content="a" * 30, reasoning_content=""),
        )
        assert len(session.frames) == 1

        # Crossing throttle_chars emits immediately.
        await bridge.on_llm_stream_output(
            result=SimpleNamespace(content="b" * 130, reasoning_content=""),
        )
        assert len(session.frames) == 2
        second = session.frames[1].payload
        assert second["progress"]["generated_chars"] == 200
        assert second["progress"]["percent"] > first["progress"]["percent"]

        # Crossing throttle_interval emits even for small char delta.
        clock.advance(0.30)
        await bridge.on_llm_stream_output(
            result=SimpleNamespace(content="c" * 20, reasoning_content=""),
        )
        assert len(session.frames) == 3
        assert session.frames[2].payload["progress"]["generated_chars"] == 220

    # Terminal event cleans up active op; subsequent chunks do not emit.
    await bridge.on_context_compression_state(
        session_ref=session,
        session_id="sess-auto",
        state={
            "operation_id": "op-auto-1",
            "status": "completed",
            "phase": "get_context_window",
            "processor": "DialogueCompressor",
        },
    )
    with context_compression_operation("op-auto-1"):
        await bridge.on_llm_stream_output(result=SimpleNamespace(content="late" * 50))
    assert len(session.frames) == 3


@pytest.mark.asyncio
async def test_bridge_manual_compact_scope_isolates_sessions_and_tracks_stages() -> None:
    clock = _FakeClock()
    bridge = CompressionProgressBridge(
        expected_chars=1000,
        throttle_chars=200,
        throttle_interval_seconds=0.25,
        clock=clock,
    )
    emitted_a: list[dict[str, Any]] = []
    emitted_b: list[dict[str, Any]] = []

    async def emit_a(payload: dict[str, Any]) -> None:
        emitted_a.append(payload)

    async def emit_b(payload: dict[str, Any]) -> None:
        emitted_b.append(payload)

    async with bridge.manual_compact_scope(
        session_id="sess-a",
        operation_id="cmp_a",
        on_emit=emit_a,
        expected_chars=1000,
    ) as sink_a:
        await sink_a.emit_stage(stage="preparing", percent=5, step_index=1)
        assert emitted_a[-1]["operation_id"] == "cmp_a"
        assert emitted_a[-1]["progress"]["stage"] == "preparing"
        assert emitted_a[-1]["progress"]["percent"] == 5

        # Offloader starts and finishes.
        await bridge.on_context_compression_state(
            session_id="sess-a",
            state={
                "operation_id": "core-offload-1",
                "status": "started",
                "phase": "active_compress",
                "processor": "MessageSummaryOffloader",
                "before": {"messages": 20, "tokens": 50_000},
            },
        )
        assert emitted_a[-1]["progress"]["stage"] == "offloading"
        assert emitted_a[-1]["progress"]["percent"] == 12

        await bridge.on_context_compression_state(
            session_id="sess-a",
            state={
                "operation_id": "core-offload-1",
                "status": "completed",
                "phase": "active_compress",
                "processor": "MessageSummaryOffloader",
            },
        )
        assert emitted_a[-1]["progress"]["percent"] == 15

        # RoundLevelCompressor starts and streams chunks.
        await bridge.on_context_compression_state(
            session_id="sess-a",
            state={
                "operation_id": "core-round-1",
                "status": "started",
                "phase": "active_compress",
                "processor": "RoundLevelCompressor",
                "before": {"messages": 20, "tokens": 50_000},
            },
        )
        assert emitted_a[-1]["operation_id"] == "cmp_a"
        assert emitted_a[-1]["progress"]["stage"] == "summarizing"
        assert emitted_a[-1]["progress"]["percent"] == 15

        with context_compression_operation("core-round-1"):
            await bridge.on_llm_stream_output(result=SimpleNamespace(content="x" * 500))
            await bridge.on_llm_stream_output(result=SimpleNamespace(content="y" * 600))

        percents = [item["progress"]["percent"] for item in emitted_a]
        assert percents == sorted(percents)
        assert emitted_a[-1]["progress"]["generated_chars"] == 1100
        assert 92 <= emitted_a[-1]["progress"]["percent"] <= 95

        # Unrelated session B receives nothing from session A.
        assert emitted_b == []

        await sink_a.emit_stage(stage="committing", percent=96, step_index=4)
        assert emitted_a[-1]["progress"]["stage"] == "committing"
        assert emitted_a[-1]["progress"]["percent"] == 96

        done_progress = sink_a.build_completed_progress()
        assert done_progress["stage"] == "completed"
        assert done_progress["percent"] == 100
        assert done_progress["generated_chars"] == 1100

    # After scope exits, sink is unregistered cleanly.
    assert "sess-a" not in bridge._manual_sinks


@pytest.mark.asyncio
async def test_handle_command_compact_streams_progress_and_enterprise_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from types import ModuleType
    from unittest.mock import AsyncMock

    from openjiuwen.core.runner import Runner
    from openjiuwen.core.runner.callback.events import ContextEvents, LLMCallEvents

    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.handlers import commands as commands_module

    monkeypatch.setattr(commands_module, "is_enterprise", lambda: False)
    monkeypatch.setattr(commands_module, "append_history_record", lambda **_: None)
    monkeypatch.setattr(commands_module, "append_compact_history_records", lambda **_: None)
    obs_sdk = ModuleType("openjiuwen.harness.observability")
    obs_sdk.open_agent_run_span = lambda **_: None  # type: ignore[attr-defined]
    obs_sdk.close_agent_run_span = lambda *args, **kwargs: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openjiuwen.harness.observability", obs_sdk)
    obs_swarm = ModuleType("jiuwenswarm.agents.harness.agent_observability")
    obs_swarm.sync_agent_observability = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jiuwenswarm.agents.harness.agent_observability", obs_swarm)

    pushes: list[dict[str, Any]] = []
    send_response = AsyncMock()

    async def fake_send_push(item: dict[str, Any]) -> None:
        pushes.append(item)

    async def fake_compress_context(**_: Any) -> dict[str, Any]:
        fw = Runner.callback_framework
        await fw.trigger(
            ContextEvents.CONTEXT_COMPRESSION_STATE,
            session_id="sess-stream-compact",
            state={
                "operation_id": "core-op-stream-1",
                "status": "started",
                "phase": "active_compress",
                "processor": "RoundLevelCompressor",
                "before": {"messages": 50, "tokens": 150_000, "context_percent": 82},
                "summary": "Compressing 50 messages",
            },
        )
        with context_compression_operation("core-op-stream-1"):
            await fw.trigger(
                LLMCallEvents.LLM_STREAM_OUTPUT,
                result=SimpleNamespace(content="", reasoning_content="r" * 400),
            )
            await fw.trigger(
                LLMCallEvents.LLM_STREAM_OUTPUT,
                result=SimpleNamespace(content="s" * 1200, reasoning_content=""),
            )
        await fw.trigger(
            ContextEvents.CONTEXT_COMPRESSION_STATE,
            session_id="sess-stream-compact",
            state={
                "operation_id": "core-op-stream-1",
                "status": "completed",
                "phase": "active_compress",
                "processor": "RoundLevelCompressor",
            },
        )
        return {
            "result": "compressed",
            "stats": {"raw_total_tokens": 150_000, "total_tokens": 25_000},
            "summary": "Compacted summary text",
            "state": {
                "processor": "RoundLevelCompressor",
                "before": {"messages": 50, "tokens": 150_000},
            },
        }

    agent = SimpleNamespace(
        compress_context=fake_compress_context,
        get_context_usage_event=AsyncMock(return_value=None),
    )
    request = AgentRequest(
        request_id="req-stream-1",
        channel_id="web",
        session_id="sess-stream-compact",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "agent"},
    )
    ctx = SimpleNamespace(
        request=request,
        services=SimpleNamespace(
            agent_manager=SimpleNamespace(
                get_agent_for_session_nowait=lambda **_: agent,
                get_agent=AsyncMock(return_value=agent),
            ),
            send_push=fake_send_push,
        ),
        sink=SimpleNamespace(send_response=send_response),
    )

    await commands_module.handle_command_compact(ctx)

    compression_pushes = [
        item["payload"]
        for item in pushes
        if item["payload"].get("event_type") == "context.compression_state"
    ]
    assert len(compression_pushes) >= 3
    running_pushes = [p for p in compression_pushes if p.get("status") == "running"]
    assert running_pushes
    assert any(p["progress"]["generated_chars"] >= 1600 for p in running_pushes)
    assert compression_pushes[-1]["status"] == "completed"
    assert compression_pushes[-1]["progress"]["percent"] == 100
    assert compression_pushes[-1]["progress"]["generated_chars"] == 1600

    # Verify Enterprise status endpoint returns live progress & started_at.
    op_key = commands_module._compact_operation_key(request)
    op = commands_module._CompactOperation(
        operation_id="cmp_status_1",
        session_id="sess-stream-compact",
        status="running",
        started_at=1700000000.0,
        progress={"stage": "summarizing", "percent": 62, "generated_chars": 1800},
    )
    commands_module._COMPACT_OPERATIONS[op_key] = op
    try:
        status_response = AsyncMock()
        status_ctx = SimpleNamespace(
            request=AgentRequest(
                request_id="req-status-1",
                channel_id="web",
                session_id="sess-stream-compact",
                req_method=ReqMethod.COMMAND_COMPACT_STATUS,
                params={"operation_id": "cmp_status_1"},
            ),
            services=ctx.services,
            sink=SimpleNamespace(send_response=status_response),
        )
        await commands_module.handle_command_compact_status(status_ctx)
        status_resp = status_response.await_args.args[0]
        assert status_resp.ok is True
        assert status_resp.payload["status"] == "running"
        assert status_resp.payload["started_at"] == 1700000000.0
        assert status_resp.payload["progress"]["percent"] == 62
    finally:
        commands_module._COMPACT_OPERATIONS.pop(op_key, None)
