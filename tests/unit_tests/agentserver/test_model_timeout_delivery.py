# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import sys

import pytest
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error

from jiuwenswarm.agents.harness.common.rails import llm_retry_notify_rail
from jiuwenswarm.agents.harness.common.rails.llm_retry_notify_rail import NotifyingLLMRetryRail
from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import _parse_stream_chunk


@pytest.mark.parametrize("stage", ["first_chunk", "idle_chunk", "request"])
def test_timeout_delivery_matches_task_failed(stage):
    details = {"stage": stage, "call_id": "call", "error_code": StatusCode.MODEL_CALL_FAILED.code}
    source = {"error_details": {**details, "secret": "hidden"}}
    direct = SimpleNamespace(type="error", payload={"error": "181001", **source})
    task = SimpleNamespace(type="controller_output", payload={
        "type": "task_failed", "metadata": source, "data": [{"text": "181001"}],
    })
    event = _parse_stream_chunk(direct)
    assert _parse_stream_chunk(task) == event
    assert event["code"] == f"llm_{stage}_timeout"
    assert event["error_details"] == {**details, "context_usage_percent": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [True, False])
async def test_first_chunk_deadline_stops_retry_and_preserves_error(legacy):
    rail = NotifyingLLMRetryRail(max_retries=2)
    message = ("LLM stream timeout: stream frame timeout: stage=first_chunk, timeout=300s, "
               "chunk_count=0, first_chunk_elapsed=300.01s, total_elapsed=300.01s, model=demo")
    details = None if legacy else dict(stage="first_chunk", chunk_count=0, timeout_seconds=300,
                                       elapsed_seconds=300.01, call_id="this-call",
                                       error_code=StatusCode.MODEL_CALL_FAILED.code)
    ctx = SimpleNamespace(extra={}, request_retry=Mock(), session=SimpleNamespace(write_stream=AsyncMock()),
                          exception=build_error(StatusCode.MODEL_CALL_FAILED, error_msg=message, details=details))
    await rail.before_invoke(ctx)
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_not_called()
    ctx.session.write_stream.assert_awaited_once()
    event = _parse_stream_chunk(ctx.session.write_stream.await_args.args[0])
    assert event["code"] == "llm_first_chunk_timeout"
    assert message in event["error"]
    assert event["error_details"]["error_code"] == ctx.exception.code
    assert event["error_details"]["retry_count"] == 0
    assert event["error_details"]["timeout_seconds"] == 300
    if not legacy:
        assert event["error_details"]["call_id"] == "this-call"


@pytest.mark.asyncio
@pytest.mark.parametrize("stage, chunks", [("first_chunk", 0), ("idle_chunk", 3)])
async def test_short_timeout_or_idle_keeps_retry_limit(stage, chunks):
    rail = NotifyingLLMRetryRail(max_retries=1, backoff_seconds=[2])
    ctx = SimpleNamespace(extra={}, request_retry=Mock(), session=SimpleNamespace(write_stream=AsyncMock()))
    for _ in range(2):
        ctx.exception = build_error(StatusCode.MODEL_CALL_FAILED, error_msg="LLM stream timeout",
                                    details=dict(stage=stage, chunk_count=chunks, timeout_seconds=60,
                                                 elapsed_seconds=5 if not chunks else 70))
        await rail.on_model_exception(ctx)
    ctx.request_retry.assert_called_once_with(delay_seconds=2)
    event = _parse_stream_chunk(ctx.session.write_stream.await_args.args[0])
    assert event["code"] == f"llm_{stage}_timeout"
    assert event["error_details"]["retry_count"] == 1
    assert event["error_details"]["cumulative_wait_seconds"] == (12 if not chunks else 142)


@pytest.mark.asyncio
async def test_legacy_short_transport_timeout_still_retries():
    rail = NotifyingLLMRetryRail(max_retries=1, backoff_seconds=[2])
    message = ("LLM stream timeout: stream frame timeout: stage=first_chunk, timeout=300s, "
               "chunk_count=0, first_chunk_elapsed=1.25s, total_elapsed=1.25s, model=demo")
    ctx = SimpleNamespace(extra={}, request_retry=Mock(), session=SimpleNamespace(write_stream=AsyncMock()),
                          exception=build_error(StatusCode.MODEL_CALL_FAILED, error_msg=message))
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_called_once_with(delay_seconds=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed, timeout", [(None, 60), ("unknown", 60), (60, "unknown")])
async def test_unconfirmed_first_chunk_deadline_keeps_retry(elapsed, timeout):
    rail = NotifyingLLMRetryRail(max_retries=1, backoff_seconds=[2])
    details = dict(stage="first_chunk", chunk_count=0, elapsed_seconds=elapsed, timeout_seconds=timeout)
    exc = build_error(StatusCode.MODEL_CALL_FAILED, error_msg="LLM stream timeout", details=details)
    ctx = SimpleNamespace(extra={}, request_retry=Mock(), session=None, exception=exc)
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_called_once_with(delay_seconds=2)


_LINUX_BOOTTIME, _LINUX_MONOTONIC = "boottime", "monotonic"


def _fake_platform_clocks(monkeypatch, *, wall_gap: float, awake_gap: float, platform: str = "win32"):
    """Stub only the OS clock primitives behind ``_suspend_clocks`` for ``platform``.

    The wall clock counts host suspend, the awake clock does not: a suspend shows up as
    wall time passing while the awake clock stands still. ``_suspend_clocks`` itself is
    left real so that each platform branch (API choice, unit conversion, sign) is covered.
    """
    clock = {"wall": 1000.0, "awake": 500.0}
    if platform == "win32":
        # QueryUnbiasedInterruptTime reports 100ns ticks into the ULONG64 passed by byref.
        holder = SimpleNamespace(value=0)
        fake_ctypes = SimpleNamespace(
            c_ulonglong=lambda: holder,
            byref=lambda obj: obj,
            windll=SimpleNamespace(
                kernel32=SimpleNamespace(
                    QueryUnbiasedInterruptTime=lambda ref: (
                        setattr(ref, "value", int(clock["awake"] * 1e7)) or 1
                    )
                )
            ),
        )
        monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)
        monkeypatch.setattr(
            llm_retry_notify_rail, "time", SimpleNamespace(monotonic=lambda: clock["wall"])
        )
    else:
        monkeypatch.setattr(
            llm_retry_notify_rail,
            "time",
            SimpleNamespace(
                clock_gettime=lambda clk: clock[
                    "awake" if clk == _LINUX_MONOTONIC else "wall"
                ],
                CLOCK_BOOTTIME=_LINUX_BOOTTIME,
                CLOCK_MONOTONIC=_LINUX_MONOTONIC,
            ),
        )
    monkeypatch.setattr(llm_retry_notify_rail.sys, "platform", platform)

    def _advance() -> None:
        clock["wall"] += wall_gap
        clock["awake"] += awake_gap

    return _advance


def _first_chunk_timeout_ctx(elapsed: float = 1159.34) -> SimpleNamespace:
    return SimpleNamespace(
        extra={}, request_retry=Mock(), session=SimpleNamespace(write_stream=AsyncMock()),
        exception=build_error(StatusCode.MODEL_CALL_FAILED, error_msg="LLM stream timeout",
                              details=dict(stage="first_chunk", chunk_count=0, timeout_seconds=180,
                                           elapsed_seconds=elapsed)),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["win32", "linux"])
@pytest.mark.parametrize("stage, chunks", [("first_chunk", 0), ("idle_chunk", 216)])
async def test_first_chunk_timeout_after_host_suspend_retries(monkeypatch, platform, stage, chunks):
    """Wake from host sleep: reported elapsed is the sleep, the model was never waited on."""
    advance = _fake_platform_clocks(
        monkeypatch, wall_gap=1159.34, awake_gap=0.4, platform=platform
    )
    rail = NotifyingLLMRetryRail(max_retries=1, backoff_seconds=[2])
    ctx = _first_chunk_timeout_ctx()
    ctx.exception.details.update(stage=stage, chunk_count=chunks)
    await rail.before_model_call(ctx)
    advance()
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_called_once_with(delay_seconds=2)
    written = [call.args[0] for call in ctx.session.write_stream.await_args_list]
    assert [item.type for item in written] == ["retry_notification"]
    assert ctx.extra["_llm_timeout_wait"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["win32", "linux"])
async def test_real_first_chunk_wait_without_suspend_still_stops_retry(monkeypatch, platform):
    advance = _fake_platform_clocks(
        monkeypatch, wall_gap=180.02, awake_gap=180.02, platform=platform
    )
    rail = NotifyingLLMRetryRail(max_retries=2)
    ctx = _first_chunk_timeout_ctx(elapsed=180.02)
    await rail.before_model_call(ctx)
    advance()
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_not_called()
    ctx.session.write_stream.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["win32", "linux"])
async def test_short_suspend_below_threshold_still_stops_retry(monkeypatch, platform):
    advance = _fake_platform_clocks(
        monkeypatch, wall_gap=180.02, awake_gap=160.0, platform=platform
    )
    rail = NotifyingLLMRetryRail(max_retries=2)
    ctx = _first_chunk_timeout_ctx(elapsed=180.02)
    await rail.before_model_call(ctx)
    advance()
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_not_called()


@pytest.mark.parametrize("wall_gap, awake_gap, expected", [
    (1159.34, 0.4, 1158.94),  # host suspend: wall passes, awake clock stands still
    (180.02, 180.02, 0.0),  # plain wait with no suspend: nothing must be reported
    (5.0, 9.0, 0.0),  # clock jitter can never produce a negative suspend duration
])
@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_suspended_seconds_difference_of_clocks(monkeypatch, platform, wall_gap, awake_gap, expected):
    """The suspend duration is the wall delta minus the awake delta on every platform."""
    advance = _fake_platform_clocks(
        monkeypatch, wall_gap=wall_gap, awake_gap=awake_gap, platform=platform
    )
    mark = llm_retry_notify_rail._suspend_clocks()
    advance()
    assert llm_retry_notify_rail._host_suspended_seconds(mark) == pytest.approx(expected)
    assert llm_retry_notify_rail._host_suspended_seconds(None) == 0.0


@pytest.mark.asyncio
async def test_unsupported_awake_clock_keeps_first_chunk_rule(monkeypatch):
    advance = _fake_platform_clocks(
        monkeypatch, wall_gap=1159.34, awake_gap=1159.34, platform="darwin"
    )
    monkeypatch.setattr(llm_retry_notify_rail, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    assert llm_retry_notify_rail._suspend_clocks() is None
    rail = NotifyingLLMRetryRail(max_retries=2)
    ctx = _first_chunk_timeout_ctx()
    await rail.before_model_call(ctx)
    advance()
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_not_called()


@pytest.mark.asyncio
async def test_suspend_retry_exhaustion_does_not_count_sleep_as_wait(monkeypatch):
    advance = _fake_platform_clocks(monkeypatch, wall_gap=1159.34, awake_gap=0.4)
    rail = NotifyingLLMRetryRail(max_retries=1, backoff_seconds=[2])
    ctx = _first_chunk_timeout_ctx()
    await rail.before_model_call(ctx)
    advance()
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_called_once_with(delay_seconds=2)

    # Suspend again on the retried call: budget is spent, but sleep is still not wait time.
    await rail.before_model_call(ctx)
    advance()
    await rail.on_model_exception(ctx)
    ctx.request_retry.assert_called_once_with(delay_seconds=2)
    event = _parse_stream_chunk(ctx.session.write_stream.await_args.args[0])
    assert event["code"] == "llm_first_chunk_timeout"
    assert event["error_details"]["retry_count"] == 1
    assert event["error_details"]["cumulative_wait_seconds"] == 2
