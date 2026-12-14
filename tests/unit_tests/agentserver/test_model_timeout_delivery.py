# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error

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
