# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Reference transport is private, bounded and observable with the real SDK."""

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import anthropic
import httpx
import pytest

from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig, ReferenceStreamEvent
from openjiuwen.core.common.exception.errors import FrameworkError
from openjiuwen.core.runner import Runner
from openjiuwen.core.runner.callback.events import LLMCallEvents
from openjiuwen.core.session import with_session

from jiuwenswarm.server.runtime import reference_diagnostics as diagnostics
from jiuwenswarm.server.runtime import reference_stream_diagnostics as stream_diagnostics
from jiuwenswarm.server.runtime import moa_retry
from jiuwenswarm.server.runtime.moa_progress import ReferenceProgressModel


def _sse(event, **data):
    return ("event: " + event + "\ndata: " + json.dumps({"type": event, **data}) + "\n\n").encode()


def _frames(text="final-only", *, stop="end_turn", ending=True, cache=None):
    usage = {"input_tokens": 7, "output_tokens": 0}
    if cache is not None:
        usage["cache_read_input_tokens"] = cache
    return [
        _sse("message_start", message={"id": "msg-safe", "type": "message", "role": "assistant",
             "model": "reference-model", "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}),
        _sse("content_block_start", index=0, content_block={"type": "thinking", "thinking": "", "signature": ""}),
        _sse("content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "private-reasoning"}),
        _sse("content_block_delta", index=0, delta={"type": "signature_delta", "signature": "private-signature"}),
        _sse("content_block_stop", index=0),
        _sse("content_block_start", index=1, content_block={"type": "text", "text": ""}),
        _sse("content_block_delta", index=1, delta={"type": "text_delta", "text": text}),
        _sse("content_block_stop", index=1),
        _sse("message_delta", delta={"stop_reason": stop, "stop_sequence": None}, usage={"output_tokens": 5}),
        *([_sse("message_stop")] if ending else []),
    ]


class _Body(httpx.AsyncByteStream):
    def __init__(self, frames, *, failure=None, close_failure=None, stall=None):
        self.frames = frames
        self.failure = failure
        self.close_failure = close_failure
        self.stall = stall
        self.closed = asyncio.Event()

    async def __aiter__(self):
        for frame in self.frames:
            yield frame
        if self.stall is not None:
            self.stall.set()
            await asyncio.Event().wait()
        if self.failure is not None:
            raise self.failure

    async def aclose(self):
        self.closed.set()
        if self.close_failure is not None:
            raise self.close_failure


@pytest.fixture
def records(monkeypatch):
    result = []
    original = diagnostics.LogManager.get_logger

    class Recorder:
        def info(self, _message, **fields):
            result.append(deepcopy(fields["metadata"]))

    monkeypatch.setattr(diagnostics.LogManager, "get_logger",
                        lambda name: Recorder() if name == "moa_reference" else original(name))
    monkeypatch.setattr(diagnostics, "retry_delay", lambda _error, _attempt: (0.0, "fixture"))
    return result


def _model(monkeypatch, handler):
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    sdk = anthropic.AsyncAnthropic(api_key="mock-key", base_url="https://provider.test",
                                  http_client=http_client, max_retries=0, timeout=1)
    # Skip anthropic's first-request get_platform() (asyncify + to_thread). On some CI hosts
    # that probe stalls long enough for the logical deadline to win before the stream opens,
    # turning first_output_timeout cases into deadline_exceeded.
    sdk._platform = "Other"
    model = Model(model_config=ModelRequestConfig(model="claude-reference"), model_client_config=ModelClientConfig(
        client_provider="Anthropic", api_base="https://provider.test", api_key="mock-key", timeout=1,
    ))
    monkeypatch.setattr(model._client, "_create_async_anthropic_client", lambda **_kwargs: sdk)
    monkeypatch.setattr(model._client, "_use_shared_client", lambda: True)
    return model, sdk


def _terminal(records):
    values = [entry for entry in records if entry["event"] == "terminal"]
    assert len(values) == 1
    return values[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["first_output", "idle"])
async def test_real_sdk_watchdog_retries_frozen_request_without_delivering_partial(records, monkeypatch, kind):
    bodies = []
    closing = []
    async def handler(request):
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            frames = _frames("not-delivered")[:1 if kind == "first_output" else 3]
            body = _Body(frames, stall=asyncio.Event())
        else:
            body = _Body(_frames("final-after-watchdog"))
        closing.append(body)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=body, request=request)
    model, sdk = _model(monkeypatch, handler)
    original_config = (deepcopy(model.model_config), deepcopy(model.model_client_config))
    wrapper = ReferenceProgressModel(model, reference_timeout=10,
                                     reference_first_output_timeout=0.3, reference_idle_timeout=0.06)
    try:
        result = await wrapper.invoke([{"role": "user", "content": "frozen-task"}])
    finally:
        await sdk.close()
    assert result.content == "final-after-watchdog"
    assert len(bodies) == 2 and bodies[0] == bodies[1]
    assert closing[0].closed.is_set()
    assert (model.model_config, model.model_client_config) == original_config
    for body in bodies:
        assert not any(key in body for key in ["first_output_timeout", "idle_timeout", "reference_first_output_timeout", "reference_idle_timeout"])
    failed = next(row for row in records if row["event"] == "attempt_terminal" and row["outcome"] == "error")
    assert failed["timeout_kind"] == kind and failed["timeout_source"] == "reference_watchdog"
    assert failed["retry_scheduled"] is True
    terminal = _terminal(records)
    assert terminal["outcome"] == "success" and terminal["attempt_count"] == 2
    assert terminal["logical_deadline_expired"] is False
    assert terminal.get("timeout_kind") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["logical", "parent_cancel"])
async def test_reference_logical_or_parent_cancel_never_retries_soft_watchdog_stream(records, monkeypatch, stop):
    bodies = []
    waiting = asyncio.Event()
    async def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=_Body(_frames()[:3], stall=waiting), request=request)
    model, sdk = _model(monkeypatch, handler)
    wrapper = ReferenceProgressModel(model, reference_timeout=0.2 if stop == "logical" else 2,
                                     reference_first_output_timeout=1, reference_idle_timeout=1)
    try:
        task = asyncio.create_task(wrapper.invoke([{"role": "user", "content": "task"}]))
        await asyncio.wait_for(waiting.wait(), 1)
        if stop == "parent_cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(TimeoutError):
                await task
    finally:
        await sdk.close()
    assert len(bodies) == 1
    terminal = _terminal(records)
    assert terminal["outcome"] == ("deadline_exceeded" if stop == "logical" else "cancelled")
    assert terminal["logical_deadline_expired"] is (stop == "logical")
    assert terminal["termination_source"] == ("logical_total" if stop == "logical" else "external_cancel")
    if stop == "logical":
        assert terminal["timeout_kind"] == "logical_total" and terminal["timeout_source"] == "reference_budget"
        assert terminal["timeout_budget_seconds"] == 0.2 and terminal["timeout_waited_seconds"] is None
    else:
        assert terminal.get("timeout_kind") is None and terminal.get("timeout_source") is None
    assert not any(row["event"] == "retry_wait" for row in records)


@pytest.mark.asyncio
async def test_watchdog_policy_and_trigger_survive_real_file_logger(tmp_path, monkeypatch):
    from openjiuwen.core.common.logging.default.default_impl import DefaultLogger
    from openjiuwen.core.foundation.llm import ReferenceStreamTimeoutError

    logfile = tmp_path / "moa_reference.log"
    logger = DefaultLogger("moa_reference", {
        "level": "INFO", "output": ["file"], "log_file": str(logfile),
        "structured_output_format": "json",
    })
    original_get_logger = diagnostics.LogManager.get_logger
    monkeypatch.setattr(diagnostics.LogManager, "get_logger",
                        lambda name: logger if name == "moa_reference" else original_get_logger(name))
    async def handler(request):
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=_Body(_frames()[:1], stall=asyncio.Event()), request=request)
    model, sdk = _model(monkeypatch, handler)
    try:
        with pytest.raises(ReferenceStreamTimeoutError):
            await ReferenceProgressModel(
                model, reference_timeout=2, reference_first_output_timeout=0.1,
                reference_idle_timeout=0.05, transient_max_attempts=1,
            ).invoke([{"role": "user", "content": "private-policy-input"}])
    finally:
        await sdk.close()
        logger.close()
    text = logfile.read_text()
    events = [json.loads(line[line.index("{"):])["metadata"] for line in text.splitlines()]
    terminal = next(row for row in events if row["event"] == "terminal")
    assert terminal["reference_budget_seconds"] == 2
    assert terminal["reference_first_output_timeout_seconds"] == 0.1
    assert terminal["reference_idle_timeout_seconds"] == 0.05
    assert terminal["reference_stream_timers_applicability"] == "stream"
    assert terminal["outcome"] == "first_output_timeout"
    assert terminal["timeout_kind"] == "first_output" and terminal["timeout_source"] == "reference_watchdog"
    assert terminal["termination_source"] == "first_output"
    assert terminal["timeout_budget_seconds"] == 0.1 and terminal["timeout_waited_seconds"] >= 0.1
    assert terminal["remaining_seconds"] > 0 and terminal["logical_deadline_expired"] is False
    assert "private-policy-input" not in text and "mock-key" not in text


@pytest.mark.asyncio
async def test_real_sdk_final_usage_presence_and_no_global_stream_events(records, monkeypatch):
    bodies = []

    async def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream", "request-id": "req-safe"},
                              stream=_Body(_frames()), request=request)

    model, sdk = _model(monkeypatch, handler)
    counts = {}
    subscriptions = []
    for event in [LLMCallEvents.LLM_INVOKE_INPUT, LLMCallEvents.LLM_INVOKE_OUTPUT,
                  LLMCallEvents.LLM_STREAM_INPUT, LLMCallEvents.LLM_STREAM_OUTPUT, LLMCallEvents.LLM_STREAM_COMPLETED]:
        async def capture(*args, _event=event, **kwargs):
            counts[_event] = counts.get(_event, 0) + 1
        Runner.callback_framework.register_sync(event, capture, namespace="reference-private-stream-test")
        subscriptions.append((event, capture))
    try:
        session = SimpleNamespace(get_session_id=lambda: "main-chat",
                                  write_stream=AsyncMock(side_effect=AssertionError("reference delta escaped")))

        @with_session()
        async def run(session):
            return await ReferenceProgressModel(model).invoke([{"role": "user", "content": "private-prompt"}])

        response = await run(session=session)
        session.write_stream.assert_not_awaited()
    finally:
        for event, capture in subscriptions:
            Runner.callback_framework.unregister_sync(event, capture)
        await sdk.close()
    assert response.content == "final-only"
    assert counts.get(LLMCallEvents.LLM_INVOKE_INPUT) == counts.get(LLMCallEvents.LLM_INVOKE_OUTPUT) == 1
    assert all(counts.get(event, 0) == 0 for event in [LLMCallEvents.LLM_STREAM_INPUT,
               LLMCallEvents.LLM_STREAM_OUTPUT, LLMCallEvents.LLM_STREAM_COMPLETED])
    assert bodies[0]["stream"] is True and bodies[0]["max_tokens"] == 64000
    assert "reference_stream_contract" not in json.dumps(bodies)
    terminal = _terminal(records)
    assert terminal["reference_transport_resolved"] == "stream" and terminal["outcome"] == "success"
    observed = terminal["stream_observation"]
    assert observed["response_complete_seen"] and observed["message_stop_received"] and observed["close_completed"]
    assert observed["provider_usage"]["input_count"] == 7 and observed["provider_usage"]["output_count"] == 5
    assert observed["provider_usage"]["cache_read_count"] is None
    assert "cache_read_count" not in observed["provider_usage_fields"]
    assert observed["usage_is_partial"] is False
    assert observed["observability"] == {"raw_sse_frames": False, "sse_ping": False,
                                        "network_first_byte": False, "network_idle": False}
    assert observed["sdk_first_event_seconds"] is not None
    assert observed["sdk_first_text_seconds"] is not None
    assert terminal["usage_scope"] == "core_normalized" and terminal["usage"]["cache_read_count"] == 0
    for private in ["private-prompt", "private-reasoning", "private-signature", "final-only", "mock-key"]:
        assert private not in json.dumps(records)


@pytest.mark.asyncio
async def test_attempt_mutation_cannot_change_frozen_messages_or_tools(records):
    messages = [{"role": "user", "content": "original-task"}]
    tools = [{"type": "function", "function": {"name": "inspect", "parameters": {"type": "object"}}}]
    expected_messages, expected_tools = deepcopy(messages), deepcopy(tools)
    received = []

    class MutatingModel:
        def supports_reference_streaming(self):
            return True

        async def invoke(self, *, messages, tools, **kwargs):
            received.append((deepcopy(messages), deepcopy(tools)))
            if len(received) == 1:
                messages[0]["content"] = "attempt-local-mutation"
                tools[0]["function"]["parameters"]["type"] = "attempt-local-mutation"
                raise httpx.RemoteProtocolError("stream interrupted")
            return SimpleNamespace(content="complete-final")

    response = await diagnostics.invoke_reference(MutatingModel(), messages, tools=tools, timeout=1)
    assert response.content == "complete-final"
    assert received == [(expected_messages, expected_tools), (expected_messages, expected_tools)]
    assert messages == expected_messages and tools == expected_tools
    assert _terminal(records)["attempt_count"] == 2


@pytest.mark.asyncio
async def test_midstream_retry_discards_fragments_and_reuses_frozen_input(records, monkeypatch):
    requests = []

    async def handler(request):
        requests.append(request.content)
        initial = _frames("discard-first", cache=23)[:-2]
        initial[0] = initial[0].replace(b'"input_tokens": 7', b'"input_tokens": 901')
        body = _Body(initial, failure=httpx.RemoteProtocolError("stream interrupted")) \
            if len(requests) == 1 else _Body(_frames())
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=body, request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        response = await ReferenceProgressModel(model).invoke([{"role": "user", "content": "frozen-input"}])
    finally:
        await sdk.close()
    assert len(requests) == 2 and requests[0] == requests[1]
    assert response.content == "final-only" and "discard-first" not in response.content
    terminal = _terminal(records)
    assert terminal["attempt_count"] == 2 and terminal["outcome"] == "success"
    failed = next(entry for entry in records if entry["event"] == "attempt_terminal" and entry["outcome"] == "error")
    assert failed["stream_observation"]["provider_usage"]["input_count"] == 901
    assert failed["stream_observation"]["provider_usage"]["cache_read_count"] == 23
    assert terminal["stream_observation"]["provider_usage"]["input_count"] == 7
    assert terminal["stream_observation"]["provider_usage"]["cache_read_count"] is None
    assert response.usage_metadata.input_tokens == 7 and response.usage_metadata.cache_read_tokens == 0
    starts = [entry for entry in records if entry["event"] == "attempt_start"]
    assert len({entry["attempt_id"] for entry in starts}) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 502, 503, 529])
async def test_reference_retryable_status_recovers_on_third_attempt(records, monkeypatch, status):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(status, headers={"Retry-After": "0"}, json={
                "type": "error", "error": {"type": "overloaded_error", "message": "private-provider-body"},
            }, request=request)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=_Body(_frames()), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        assert (await ReferenceProgressModel(model).invoke([{"role": "user", "content": "question"}])).content == "final-only"
    finally:
        await sdk.close()
    assert calls == 3 and _terminal(records)["attempt_count"] == 3
    assert "private-provider-body" not in json.dumps(records)


@pytest.mark.asyncio
async def test_http200_bad_sdk_json_is_parse_failure_without_retry(records, monkeypatch):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        frames = _frames()[:1] + [b'event: content_block_delta\ndata: {not-json}\n\n']
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=_Body(frames), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        with pytest.raises(FrameworkError):
            await ReferenceProgressModel(model).invoke([{"role": "user", "content": "question"}])
    finally:
        await sdk.close()
    terminal = _terminal(records)
    assert calls == 1 and terminal["outcome"] == "stream_parse_error" and terminal["http_status"] == 200
    assert any(entry["type"].endswith("JSONDecodeError") for entry in terminal["exception_chain"])


@pytest.mark.asyncio
async def test_http200_stream_error_is_failure_not_http_success(records, monkeypatch):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        frames = _frames()[:1] + [_sse("error", error={"type": "overloaded_error", "message": "private-provider-body"})]
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=_Body(frames), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        with pytest.raises(FrameworkError):
            await ReferenceProgressModel(model).invoke([{"role": "user", "content": "question"}])
    finally:
        await sdk.close()
    terminal = _terminal(records)
    assert calls == 3 and terminal["http_status"] == 200 and terminal["outcome"] == "provider_stream_error"
    assert terminal["stream_observation"]["response_complete_seen"] is False
    assert "private-provider-body" not in json.dumps(records)


@pytest.mark.asyncio
async def test_complete_close_error_does_not_regenerate(records, monkeypatch):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=_Body(_frames(), close_failure=RuntimeError("private-close-body")), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        assert (await ReferenceProgressModel(model).invoke([{"role": "user", "content": "question"}])).content == "final-only"
    finally:
        await sdk.close()
    terminal = _terminal(records)
    assert calls == 1 and terminal["outcome"] == "success"
    assert terminal["stream_observation"]["close_completed"] is False
    assert terminal["stream_observation"]["close_error_type"] is not None
    assert "private-close-body" not in json.dumps(records)


def test_observer_failure_stays_memory_only_and_its_counter_is_bounded():
    writes = []
    observer = stream_diagnostics.ReferenceStreamDiagnostics(lambda *a, **kw: writes.append(kw))
    malformed = SimpleNamespace(event="message_start", usage_fields=None)
    for _ in range(200):
        observer.observe(malformed)
    assert writes == []
    assert observer.snapshot()["diagnostic_failures"] == {"stream_observe": 128}


def test_observer_is_memory_only_and_progress_logging_is_bounded():
    writes = []
    now = [0.0]
    observer = stream_diagnostics.ReferenceStreamDiagnostics(lambda *a, **kw: writes.append(kw), clock=lambda: now[0])
    observer.observe(ReferenceStreamEvent(event="response_opened", elapsed_seconds=0, http_status=200,
                                        response_opened=True))
    assert writes == []
    observer.flush()
    assert len(writes) == 1
    for i in range(1000):
        observer.observe(ReferenceStreamEvent(event="progress", elapsed_seconds=i / 1000, sdk_event_count=i))
    assert len(writes) == 1 and len(observer._pending) == 0
    now[0] = 10
    observer.progress()
    observer.progress()
    assert len(writes) == 2
    observer.finish()
    observer.observe(ReferenceStreamEvent(event="stream_error", elapsed_seconds=11))
    observer.flush()
    assert len(writes) == 2


@pytest.mark.asyncio
async def test_auto_invoke_and_unsupported_force_do_not_inject_contract(records):
    calls = []

    async def invoke(messages, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(content="answer")

    model = SimpleNamespace(invoke=invoke)
    assert (await ReferenceProgressModel(model).invoke([{"role": "user", "content": "question"}])).content == "answer"
    assert "reference_stream_contract" not in calls[0]
    with pytest.raises(ValueError, match="reference_stream_unsupported"):
        await ReferenceProgressModel(model, reference_transport="stream").invoke([{"role": "user", "content": "question"}])
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_shared_sdk_reference_cancel_does_not_close_pool_or_ordinary_invoke(records, monkeypatch):
    entered = asyncio.Event()
    slow = _Body(_frames()[:3], stall=entered)
    requests = []

    async def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if body.get("stream"):
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=slow, request=request)
        return httpx.Response(200, json={
            "id": "ordinary-id", "type": "message", "role": "assistant", "model": "reference-model",
            "content": [{"type": "text", "text": "ordinary-result"}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 3, "output_tokens": 2},
        }, request=request)

    model, sdk = _model(monkeypatch, handler)
    before = (model.model_config.model_dump(), model.model_client_config.model_dump())
    reference = asyncio.create_task(ReferenceProgressModel(model).invoke([{"role": "user", "content": "reference"}]))
    await asyncio.wait_for(entered.wait(), 1)
    ordinary = asyncio.create_task(model.invoke(messages=[{"role": "user", "content": "ordinary"}]))
    reference.cancel("user cancellation")
    try:
        with pytest.raises(asyncio.CancelledError, match="user cancellation"):
            await reference
        assert (await ordinary).content == "ordinary-result"
        assert slow.closed.is_set() and not sdk.is_closed()
        assert before == (model.model_config.model_dump(), model.model_client_config.model_dump())
        assert len(requests) == 2
        assert "reference_stream_contract" not in json.dumps(requests)
        assert _terminal(records)["outcome"] == "cancelled"
    finally:
        await sdk.close()


@pytest.mark.asyncio
async def test_force_invoke_on_capable_model_does_not_send_stream_flag(records, monkeypatch):
    requests = []

    async def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(200, json={
            "id": "invoke-id", "type": "message", "role": "assistant", "model": "reference-model",
            "content": [{"type": "text", "text": "invoke-result"}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 3, "output_tokens": 2},
        }, request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        assert (await ReferenceProgressModel(model, reference_transport="invoke").invoke([{"role": "user", "content": "question"}])).content == "invoke-result"
    finally:
        await sdk.close()
    assert len(requests) == 1 and not requests[0].get("stream", False)
    assert _terminal(records)["reference_transport_resolved"] == "invoke"


@pytest.mark.asyncio
async def test_missing_message_stop_is_retried_without_partial_delivery(records, monkeypatch):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=_Body(_frames(ending=calls == 3)), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        assert (await ReferenceProgressModel(model).invoke([{"role": "user", "content": "question"}])).content == "final-only"
    finally:
        await sdk.close()
    assert calls == 3 and _terminal(records)["attempt_count"] == 3
    assert all(entry["stream_observation"]["response_complete_seen"] is False
               for entry in records if entry["event"] == "attempt_terminal" and entry["outcome"] == "error")


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["missing_stop_reason", "non_sse", "auth"])
async def test_stream_protocol_or_auth_errors_do_not_retry_or_fall_back(records, monkeypatch, scenario):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if scenario == "non_sse":
            return httpx.Response(200, headers={"Content-Type": "application/json"}, json={"content": "private-body"}, request=request)
        if scenario == "auth":
            return httpx.Response(403, json={"error": {"type": "overloaded_error", "message": "private-body"}}, request=request)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=_Body(_frames(stop=None)), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        with pytest.raises(FrameworkError):
            await ReferenceProgressModel(model).invoke([{"role": "user", "content": "question"}])
    finally:
        await sdk.close()
    assert calls == 1 and _terminal(records)["outcome"] != "success"
    assert "private-body" not in json.dumps(records)


@pytest.mark.asyncio
async def test_complete_refusal_empty_is_not_retried(records, monkeypatch):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=_Body(_frames(text="", stop="refusal")), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        assert (await ReferenceProgressModel(model).invoke([{"role": "user", "content": "question"}])).content == ""
    finally:
        await sdk.close()
    terminal = _terminal(records)
    assert calls == 1 and terminal["outcome"] == "empty" and terminal["empty_reason"] == "provider_refusal"


@pytest.mark.asyncio
async def test_periodic_worker_finishes_without_waiting_for_generation_deadline():
    observer = stream_diagnostics.ReferenceStreamDiagnostics(None)
    task = asyncio.create_task(observer.periodic())
    observer.observe(ReferenceStreamEvent(event="response_opened", elapsed_seconds=0))
    await asyncio.sleep(0)
    observer.finish()
    await asyncio.wait_for(task, 0.2)


@pytest.mark.asyncio
async def test_real_sdk_usage_aliases_and_absence_survive_current_file_logger(tmp_path, monkeypatch):
    from openjiuwen.core.common.logging.default.default_impl import DefaultLogger

    path = tmp_path / "moa_reference.log"
    logger = DefaultLogger("moa_reference", {"level": "INFO", "output": ["file"], "log_file": str(path),
                                            "structured_output_format": "json"})
    original = diagnostics.LogManager.get_logger
    monkeypatch.setattr(diagnostics.LogManager, "get_logger", lambda name: logger if name == "moa_reference" else original(name))

    async def handler(request):
        return httpx.Response(200, headers={"Content-Type": "text/event-stream", "request-id": "req-safe",
                                          "x-api-key": "private-header"}, stream=_Body(_frames()), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        await ReferenceProgressModel(model).invoke([{"role": "user", "content": "private-prompt"}])
    finally:
        await sdk.close()
        logger.close()
    text = path.read_text()
    events = [json.loads(line[line.index("{"):]) for line in text.splitlines()]
    records = [event["metadata"] for event in events]
    terminal = _terminal(records)
    stream = terminal["stream_observation"]
    assert stream["provider_usage"] == {"input_count": 7, "output_count": 5}
    assert stream["provider_usage_missing_fields"] == ["cache_read_count", "cache_creation_count"]
    assert stream["provider_usage_source"] == "sdk_typed_stream_events"
    assert stream["usage_is_partial"] is False and terminal["usage_scope"] == "core_normalized"
    assert stream["observability"] == {"raw_sse_frames": False, "sse_ping": False,
                                      "network_first_byte": False, "network_idle": False}
    assert stream["sdk_first_event_seconds"] >= 0 and stream["sdk_first_text_seconds"] >= 0
    assert terminal["usage"]["cache_read_count"] == 0
    assert stream["request_id"] == "req-safe" and stream["response_id"] == "msg-safe"
    opened = [entry for entry in records if entry.get("stream_event") == "response_opened"]
    assert len(opened) == 1 and opened[0]["scope"] == "stream_phase"
    assert opened[0]["http_status"] == 200
    assert [event for event in events if event["metadata"].get("stream_event") == "response_opened"][0]["status"] == "pending"
    for secret in ["private-prompt", "private-reasoning", "private-signature", "private-header", "final-only", "mock-key"]:
        assert secret not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["rate_limit_error", "overloaded_error"])
async def test_partial_sse_provider_error_restarts_frozen_call_and_only_final_text_returns(records, monkeypatch, code):
    requests = []

    async def handler(request):
        requests.append(request.content)
        frames = _frames("complete-final")
        if len(requests) < 3:
            frames = _frames("discard-attempt-" + str(len(requests)))[:-2]
            frames.append(_sse("error", error={"type": code, "message": "private-provider-body"}))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=_Body(frames), request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        result = await ReferenceProgressModel(model).invoke([{"role": "user", "content": "frozen-question"}])
    finally:
        await sdk.close()
    assert result.content == "complete-final" and "discard-attempt" not in result.content
    assert len(requests) == 3 and len(set(requests)) == 1
    assert _terminal(records)["attempt_count"] == 3
    errors = [entry for entry in records if entry["event"] == "attempt_terminal" and entry["outcome"] == "error"]
    assert len(errors) == 2 and all(entry["http_status"] == 200 for entry in errors)
    assert all(entry["stream_observation"]["provider_error_code"] == code for entry in errors)
    assert "private-provider-body" not in json.dumps(records)


@pytest.mark.asyncio
async def test_external_cancellation_during_deadline_cleanup_preserves_both_facts(records):
    cleaning = asyncio.Event()

    class CleaningModel:
        async def invoke(self, **kwargs):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cleaning.set()
                await asyncio.Event().wait()

    task = asyncio.create_task(diagnostics.invoke_reference(
        CleaningModel(), [{"role": "user", "content": "question"}], tools=None,
        timeout=0.05, reference_transport="invoke",
    ))
    await asyncio.wait_for(cleaning.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    terminal = _terminal(records)
    assert terminal["outcome"] == "cancelled" and terminal["logical_deadline_expired"] is True


@pytest.mark.asyncio
async def test_reference_stream_deadline_cancels_once_and_leaves_pool_open(records, monkeypatch):
    entered = asyncio.Event()
    body = _Body(_frames()[:3], stall=entered)
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=body, request=request)

    model, sdk = _model(monkeypatch, handler)
    try:
        with pytest.raises(TimeoutError):
            await ReferenceProgressModel(model, reference_timeout=0.05).invoke([{"role": "user", "content": "question"}])
        # 超时的流关闭由清理协程异步完成；显式等待关闭事件，避免并行跑测时
        # 因调度延迟在关闭尚未落定时断言而假红。
        await asyncio.wait_for(body.closed.wait(), 1)
        assert body.closed.is_set() and not sdk.is_closed()
    finally:
        await sdk.close()
    terminal = _terminal(records)
    assert calls == 1 and terminal["outcome"] == "deadline_exceeded"
    assert terminal["logical_deadline_expired"] is True
    assert terminal["stream_observation"]["usage_is_partial"] is True


@pytest.mark.parametrize("shape", ["flat", "nested"])
@pytest.mark.parametrize("code", ["rate_limit_error", "overloaded_error"])
def test_structured_sse_code_does_not_depend_on_log_observer(shape, code):
    error = RuntimeError("not classified from this text")
    error.body = {"type": code} if shape == "flat" else {"error": {"type": code}}
    error.status_code = 200
    assert moa_retry.retry_reason(error, jev=False, reference=True) in {
        "provider_stream_rate_limit", "provider_stream_overloaded",
    }
    error.__cause__ = httpx.ProxyError("403 Forbidden")
    assert moa_retry.retry_reason(error, jev=False, reference=True) is None
    error.__cause__ = ValueError("parse failed")
    assert moa_retry.retry_reason(error, jev=False, reference=True) is None
