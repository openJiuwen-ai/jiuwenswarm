# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Reference and JEV retries retain one logical budget and safe diagnostics."""

import asyncio
from copy import deepcopy
import json
import ssl
from types import SimpleNamespace

import httpx
import pytest

from jiuwenswarm.server.runtime import jev_diagnostics, moa_retry, reference_diagnostics
# Imported here so its first import, which _emit defers and which takes most of a second,
# does not land inside the tens-of-milliseconds deadlines the JEV tests measure.
from jiuwenswarm.server.runtime import moa_policy_evolution  # noqa: F401
from jiuwenswarm.server.runtime.moa_progress import ProgressJevSystemOneClient, ReferenceProgressModel


@pytest.fixture
def events(monkeypatch):
    records = []
    original_get_logger = reference_diagnostics.LogManager.get_logger

    class Recorder:
        def info(self, _message, *_args, **fields):
            metadata = fields.get("metadata", {})
            if "event" in metadata:
                records.append(deepcopy(metadata))

        warning = info
        error = info

    monkeypatch.setattr(
        reference_diagnostics.LogManager, "get_logger",
        lambda name: Recorder() if name in {"moa_reference", "moa_jev"} else original_get_logger(name),
    )
    monkeypatch.setattr(moa_retry.random, "uniform", lambda _a, _b: 0.0)
    return records


def test_event_recorder_preserves_other_logger_namespaces(request):
    manager = reference_diagnostics.LogManager
    ordinary = {name: manager.get_logger(name) for name in ("agent", "common", "llm")}
    request.getfixturevalue("events")
    assert all(manager.get_logger(name) is logger for name, logger in ordinary.items())


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["first_output", "idle"])
async def test_typed_watchdog_retry_does_not_depend_on_diagnostics(events, monkeypatch, kind):
    from openjiuwen.core.foundation.llm import ReferenceStreamTimeoutError

    calls = []
    monkeypatch.setattr(reference_diagnostics, "retry_delay", lambda _error, _attempt: (0.0, "fixture"))
    def unavailable(*_args, **_kwargs):
        raise RuntimeError("diagnostic unavailable")
    monkeypatch.setattr(reference_diagnostics, "ReferenceStreamDiagnostics", unavailable)

    async def invoke(messages, *, tools, max_tokens, tracer_record_data, reference_stream_contract):
        calls.append(deepcopy(messages))
        assert reference_stream_contract.first_output_timeout == 0.03
        assert reference_stream_contract.idle_timeout == 0.02
        if len(calls) == 1:
            messages[0]["content"] = "attempt-local mutation"
            raise ReferenceStreamTimeoutError(kind, budget_seconds=0.02, waited_seconds=0.02)
        return SimpleNamespace(content="final-only")

    model = _model(invoke)
    model.supports_reference_streaming = lambda: True
    original = [{"role": "user", "content": "frozen-input"}]
    wrapper = ReferenceProgressModel(model, reference_timeout=0.5,
                                     reference_first_output_timeout=0.03, reference_idle_timeout=0.02)
    assert (await wrapper.invoke(original)).content == "final-only"
    assert len(calls) == 2 and calls[0] == calls[1] == original
    first = next(row for row in events if row["event"] == "attempt_terminal")
    assert first["timeout_kind"] == kind and first["timeout_source"] == "reference_watchdog"
    assert first["retry_reason"] == "reference_" + kind + "_timeout"
    assert first["retry_scheduled"] is True
    terminal = next(row for row in events if row["event"] == "terminal")
    assert terminal["outcome"] == "success" and terminal.get("timeout_kind") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["construct", "observe", "write", "finish"])
async def test_trusted_completion_prevents_retry_when_diagnostics_fail(events, monkeypatch, failure):
    from openjiuwen.core.foundation.llm import ReferenceStreamEvent
    from jiuwenswarm.server.runtime.reference_stream_diagnostics import ReferenceStreamDiagnostics

    monkeypatch.setattr(reference_diagnostics, "retry_delay", lambda _error, _attempt: (0.0, "fixture"))
    def unavailable(*_args, **_kwargs):
        raise RuntimeError("diagnostic unavailable")
    if failure == "construct":
        monkeypatch.setattr(reference_diagnostics, "ReferenceStreamDiagnostics", unavailable)
    elif failure == "observe":
        monkeypatch.setattr(ReferenceStreamDiagnostics, "observe", unavailable)
    elif failure == "finish":
        monkeypatch.setattr(ReferenceStreamDiagnostics, "finish", unavailable)
    else:
        monkeypatch.setattr(reference_diagnostics._ReferenceCall, "emit", unavailable)
    calls = 0
    original = ConnectionError("post-completion callback failed")

    async def invoke(messages, *, tools, max_tokens, tracer_record_data, reference_stream_contract):
        nonlocal calls
        calls += 1
        reference_stream_contract.observer(ReferenceStreamEvent(
            event="message_stop", elapsed_seconds=0.01,
            message_stop_received=True, response_complete_seen=True,
        ))
        raise original

    model = _model(invoke)
    model.supports_reference_streaming = lambda: True
    # The provider's error must come straight back, so the deadline only has to stay
    # out of the way. A loaded CI worker spent 2 s in this test: a 0.5 s deadline
    # expired first and the call raised TimeoutError in place of the error.
    with pytest.raises(ConnectionError) as caught:
        await ReferenceProgressModel(model, reference_timeout=30).invoke([])
    assert caught.value is original and calls == 1


@pytest.mark.asyncio
async def test_diagnostic_finish_failure_preserves_completed_result(events, monkeypatch):
    from openjiuwen.core.foundation.llm import ReferenceStreamEvent
    from jiuwenswarm.server.runtime.reference_stream_diagnostics import ReferenceStreamDiagnostics

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("diagnostic finalization unavailable")
    monkeypatch.setattr(ReferenceStreamDiagnostics, "finish", unavailable)
    response = SimpleNamespace(content="completed-result")
    async def invoke(messages, *, tools, max_tokens, tracer_record_data, reference_stream_contract):
        reference_stream_contract.observer(ReferenceStreamEvent(
            event="message_stop", elapsed_seconds=0.01,
            message_stop_received=True, response_complete_seen=True,
        ))
        return response
    model = _model(invoke)
    model.supports_reference_streaming = lambda: True
    assert await ReferenceProgressModel(model, reference_timeout=0.5).invoke([]) is response
    terminal = next(row for row in events if row["event"] == "terminal")
    assert terminal["outcome"] == "success" and terminal["attempt_count"] == 1


@pytest.mark.asyncio
async def test_late_old_attempt_completion_cannot_complete_new_attempt(events, monkeypatch):
    from openjiuwen.core.foundation.llm import ReferenceStreamEvent, ReferenceStreamTimeoutError

    monkeypatch.setattr(reference_diagnostics, "retry_delay", lambda _error, _attempt: (0.0, "fixture"))
    observers = []
    async def invoke(messages, *, tools, max_tokens, tracer_record_data, reference_stream_contract):
        observers.append(reference_stream_contract.observer)
        if len(observers) == 2:
            observers[0](ReferenceStreamEvent(event="message_stop", elapsed_seconds=0.01,
                                             message_stop_received=True, response_complete_seen=True))
        if len(observers) < 3:
            raise ReferenceStreamTimeoutError("idle", budget_seconds=0.01, waited_seconds=0.01)
        return SimpleNamespace(content="third-attempt")
    model = _model(invoke)
    model.supports_reference_streaming = lambda: True
    assert (await ReferenceProgressModel(model, reference_timeout=0.5).invoke([])).content == "third-attempt"
    assert len(observers) == 3


@pytest.mark.asyncio
async def test_invoke_transport_does_not_apply_stream_watchdogs(events):
    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        await asyncio.sleep(0.02)
        return SimpleNamespace(content="non-streaming")
    wrapper = ReferenceProgressModel(_model(invoke), reference_transport="invoke", reference_timeout=0.2,
                                     reference_first_output_timeout=0.001, reference_idle_timeout=0.001)
    assert (await wrapper.invoke([])).content == "non-streaming"
    terminal = next(row for row in events if row["event"] == "terminal")
    assert terminal["reference_stream_timers_applicability"] == "not_applicable"
    assert terminal["reference_budget_seconds"] == 0.2


@pytest.mark.asyncio
async def test_spent_logical_budget_is_not_relabelled_as_soft_watchdog(events, monkeypatch):
    from openjiuwen.core.foundation.llm import ReferenceStreamTimeoutError

    clock = {"now": 0.0}
    monkeypatch.setattr(reference_diagnostics, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    monkeypatch.setattr(reference_diagnostics, "retry_delay", lambda _error, _attempt: (0.0, "fixture"))
    calls = 0
    async def invoke(messages, *, tools, max_tokens, tracer_record_data, reference_stream_contract):
        nonlocal calls
        calls += 1
        clock["now"] = 0.3
        raise ReferenceStreamTimeoutError("first_output", budget_seconds=0.1, waited_seconds=0.1)
    model = _model(invoke)
    model.supports_reference_streaming = lambda: True
    with pytest.raises(TimeoutError):
        await ReferenceProgressModel(model, reference_timeout=0.2).invoke([])
    terminal = next(row for row in events if row["event"] == "terminal")
    assert calls == 1 and terminal["outcome"] == "deadline_exceeded"
    assert terminal["logical_deadline_expired"] is True and terminal["remaining_seconds"] == 0
    assert terminal["termination_source"] == "logical_total"
    assert terminal["timeout_kind"] == "logical_total" and terminal["timeout_source"] == "reference_budget"
    assert terminal["timeout_budget_seconds"] == 0.2 and terminal["timeout_waited_seconds"] is None
    assert terminal["preceding_timeout"]["timeout_kind"] == "first_output"


@pytest.mark.asyncio
async def test_external_cancel_preserves_prior_soft_cause_without_claiming_timeout(events):
    from openjiuwen.core.foundation.llm import ReferenceStreamTimeoutError

    calls = 0
    async def invoke(messages, *, tools, max_tokens, tracer_record_data, reference_stream_contract):
        nonlocal calls
        calls += 1
        try:
            raise ReferenceStreamTimeoutError("idle", budget_seconds=0.1, waited_seconds=0.1)
        except ReferenceStreamTimeoutError:
            raise asyncio.CancelledError()
    model = _model(invoke)
    model.supports_reference_streaming = lambda: True
    with pytest.raises(asyncio.CancelledError):
        await ReferenceProgressModel(model, reference_timeout=0.5).invoke([])
    terminal = next(row for row in events if row["event"] == "terminal")
    assert calls == 1 and terminal["outcome"] == "cancelled"
    assert terminal["termination_source"] == "external_cancel"
    assert all(terminal.get(name) is None for name in ["timeout_kind", "timeout_source", "timeout_budget_seconds", "timeout_waited_seconds"])
    assert terminal["preceding_timeout"]["timeout_kind"] == "idle"
    assert terminal["logical_deadline_expired"] is False


@pytest.mark.parametrize("status", [400, 401, 403, 404, 407, 422])
def test_watchdog_signal_does_not_override_nonretryable_http_cause(status):
    from openjiuwen.core.foundation.llm import ReferenceStreamTimeoutError

    error = ReferenceStreamTimeoutError("idle", budget_seconds=0.1, waited_seconds=0.1)
    error.__cause__ = _http_error(status)
    assert moa_retry.retry_reason(error, jev=False, reference=True) is None
    assert moa_retry.retry_reason(error, jev=True) is None


def _http_error(status, retry_after="0"):
    request = httpx.Request("POST", "https://user:secret@provider.test/messages?key=hidden")
    response = httpx.Response(status, headers={"Retry-After": retry_after}, request=request)
    return httpx.HTTPStatusError("private response payload", request=request, response=response)


def _model(invoke):
    return SimpleNamespace(invoke=invoke)


@pytest.mark.asyncio
@pytest.mark.parametrize("success_attempt", [1, 2, 3])
async def test_reference_429_budget_and_attempt_ids(events, success_attempt):
    calls = []
    response = SimpleNamespace(content="private final text", provider_metadata={"stop_reason": "end_turn"})

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        calls.append((messages, tools, max_tokens))
        await tracer_record_data(llm_params={"model": "generic", "max_tokens": max_tokens})
        if len(calls) < success_attempt:
            raise _http_error(429)
        return response

    messages = ["private task"]
    wrapper = ReferenceProgressModel(_model(invoke), reference_timeout=0.3)
    assert await wrapper.invoke(messages) is response
    assert calls == [(messages, None, 64000)] * success_attempt
    assert len([event for event in events if event["event"] == "start"]) == 1
    terminals = [event for event in events if event["event"] == "terminal"]
    assert len(terminals) == 1 and terminals[0]["outcome"] == "success"
    starts = [event for event in events if event["event"] == "attempt_start"]
    assert len({event["attempt_id"] for event in starts}) == success_attempt
    assert len({event["reference_call_id"] for event in events}) == 1
    assert starts[-1]["remaining_seconds"] <= starts[0]["remaining_seconds"]
    for event in events:
        if event["event"] == "attempt_terminal" and event["outcome"] == "error":
            assert event["http_status"] == 429 and event["availability"]["http_status"] is True
            assert "http_status" in event["available_fields"] and "http_status" not in event["missing_fields"]
    serialized = json.dumps(events)
    for private in ["private task", "private final text", "private response payload", "user:secret", "key=hidden"]:
        assert private not in serialized


@pytest.mark.asyncio
async def test_reference_three_failures_and_retry_after_exceeds_budget(events):
    calls = 0

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        nonlocal calls
        calls += 1
        raise _http_error(429)

    with pytest.raises(httpx.HTTPStatusError):
        await ReferenceProgressModel(_model(invoke), reference_timeout=0.2).invoke([])
    assert calls == 3
    assert [event for event in events if event["event"] == "terminal"][0]["attempt_count"] == 3
    calls = 0

    async def too_late(messages, *, tools, max_tokens, tracer_record_data):
        nonlocal calls
        calls += 1
        raise _http_error(429, "1000")

    with pytest.raises(httpx.HTTPStatusError):
        await ReferenceProgressModel(_model(too_late), reference_timeout=0.2).invoke([])
    assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 407, 500])
async def test_reference_other_statuses_never_retry(events, status):
    calls = 0

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        nonlocal calls
        calls += 1
        raise _http_error(status)

    with pytest.raises(httpx.HTTPStatusError):
        await ReferenceProgressModel(_model(invoke)).invoke([])
    assert calls == 1


@pytest.mark.asyncio
async def test_reference_deadline_is_not_reset_between_attempts(events):
    calls = 0

    # Same margin as the JEV deadline test: 15 ms was not enough for a loaded CI worker
    # to finish the first attempt before the shared deadline.
    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.2)
        raise _http_error(429)

    with pytest.raises(TimeoutError):
        await ReferenceProgressModel(_model(invoke), reference_timeout=0.3).invoke([])
    assert calls == 2
    terminal = [event for event in events if event["event"] == "terminal"]
    assert len(terminal) == 1 and terminal[0]["outcome"] == "deadline_exceeded"


@pytest.mark.asyncio
async def test_reference_cancel_during_retry_wait_propagates(events, monkeypatch):
    waiting = asyncio.Event()
    original_sleep = asyncio.sleep

    async def sleep(delay):
        waiting.set()
        await original_sleep(100)

    monkeypatch.setattr(reference_diagnostics.asyncio, "sleep", sleep)

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        raise _http_error(429)

    task = asyncio.create_task(ReferenceProgressModel(_model(invoke)).invoke([]))
    await waiting.wait()
    task.cancel("user cancelled")
    with pytest.raises(asyncio.CancelledError, match="user cancelled"):
        await task
    terminals = [event for event in events if event["event"] == "terminal"]
    assert len(terminals) == 1 and terminals[0]["outcome"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("stop,empty_reason", [("max_tokens", "output_limit"),
                                               ("end_turn", "normal_stop_without_text"), (None, "unknown")])
async def test_reference_empty_stop_and_blocks_are_metadata_only(events, stop, empty_reason):
    calls = 0
    response = SimpleNamespace(
        content="", reasoning_content="reasoning-private", provider_metadata={"stop_reason": stop},
        metadata={"anthropic_content_blocks": [{"type": "thinking", "thinking": "reasoning-private",
                                                 "signature": "signature-private"}, {"type": "text", "text": ""}]},
    )

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        nonlocal calls
        calls += 1
        return response

    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response
    assert calls == 1
    terminal = [event for event in events if event["event"] == "terminal"][0]
    assert terminal["outcome"] == "empty" and terminal["empty_reason"] == empty_reason
    assert terminal["reasoning_length"] == len("reasoning-private")
    assert terminal["response_blocks"][0]["thinking_length"] == len("reasoning-private")
    assert "reasoning-private" not in json.dumps(events) and "signature-private" not in json.dumps(events)


def test_retry_hint_precedence_and_classification():
    error = _http_error(429, "20")
    error.response.headers["retry-after-ms"] = "25"
    assert moa_retry.retry_delay(error, 1) == (0.025, "retry_after_ms")
    assert moa_retry.retry_reason(error, jev=False) == "http_429"
    assert moa_retry.retry_reason(_http_error(529), jev=True) == "http_529"
    error.__cause__ = ssl.SSLCertVerificationError("certificate verify failed")
    assert moa_retry.retry_reason(error, jev=True) is None


@pytest.mark.parametrize("attempt,expected", [(1, 1.25), (2, 2.25)])
def test_missing_or_invalid_hint_uses_bounded_jitter(monkeypatch, attempt, expected):
    def jitter(lower, upper):
        assert (lower, upper) == (0.0, 0.25)
        return upper

    monkeypatch.setattr(moa_retry.random, "uniform", jitter)
    assert moa_retry.retry_delay(_http_error(429, "invalid"), attempt) == (expected, "backoff_jitter")


@pytest.mark.asyncio
async def test_jev_transport_retry_reuses_request_and_decreases_timeout(events, monkeypatch):
    from openjiuwen.core.foundation.llm.system_one import JevSystemOneClient

    calls = []
    response = object()
    original = httpx.ConnectError("connection failed")

    async def invoke(self, state, questions, *, model, request_timeout):
        calls.append((state, questions, request_timeout))
        if len(calls) < 3:
            raise original
        return response

    monkeypatch.setattr(JevSystemOneClient, "system_one", invoke)
    monkeypatch.setattr(jev_diagnostics, "retry_delay", lambda _error, _attempt: (0, "test"))
    client = ProgressJevSystemOneClient(api_key="mock-key")
    try:
        assert client.max_retries == 0
        state, questions = {"proposal": "private-body"}, {"reference-1": {"type": "score"}}
        assert await client.system_one(state, questions, request_timeout=0.2) is response
        assert len(calls) == 3 and all(call[0] is state and call[1] is questions for call in calls)
        assert 0 < calls[-1][2] <= calls[0][2] <= 0.2
        assert len([event for event in events if event["event"] == "terminal"]) == 1
        assert "private-body" not in json.dumps(events)
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ValueError("invalid score"), _http_error(401),
                                    ssl.SSLCertVerificationError("certificate verify failed")])
async def test_jev_nonretry_errors_preserve_identity(events, error):
    calls = 0

    async def invoke(**kwargs):
        nonlocal calls
        calls += 1
        raise error

    with pytest.raises(type(error)) as caught:
        await jev_diagnostics.invoke_jev(invoke, {}, {}, model=None, request_timeout=0.2,
                                         max_attempts=3, default_timeout=30)
    assert caught.value is error and calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 529])
async def test_jev_native_http_status_retries_are_not_multiplied(events, status):
    from openjiuwen.harness.prompts.moa_jev import build_jev_question

    requests = []

    async def transport(request):
        requests.append(request.content)
        if len(requests) < 3:
            return httpx.Response(status, headers={"Retry-After": "0"}, request=request)
        return httpx.Response(200, json={"model": "test", "answers": {"execution_quality": {"type": "score", "score": 1.8, "confidence": 0.9, "legend": {"0": "low", "1": "medium", "2": "high"}, "probabilities": {"0": 0.0, "1": 0.2, "2": 0.8}}}, "usage": {"input_tokens": 0, "output_tokens": 0}}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http_client:
        client = ProgressJevSystemOneClient(api_key="mock-key", http_client=http_client)
        # Leave room for response handling and logging on loaded CI workers.
        await client.system_one({"state": "private"}, {"execution_quality": build_jev_question()}, request_timeout=30)
    assert len(requests) == 3 and len(set(requests)) == 1
    retry_waits = [event for event in events if event["event"] == "retry_wait"]
    assert [(event["retry_reason"], event["delay_source"], event["planned_delay_seconds"])
            for event in retry_waits] == [(f"http_{status}", "retry_after", 0.0)] * 2
    [terminal] = [event for event in events if event["event"] == "terminal"]
    assert terminal["outcome"] == "success" and terminal["attempt_count"] == 3


@pytest.mark.asyncio
async def test_native_jev_schema_error_never_retries_or_logs_payload(events):
    from openjiuwen.core.common.exception.errors import FrameworkError
    from openjiuwen.harness.prompts.moa_jev import build_jev_question

    calls = 0

    async def transport(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"model": "test", "usage": {"input_tokens": 0, "output_tokens": 0},
            "answers": {"execution_quality": {"type": "score", "score": "private-provider-response"}}}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http_client:
        client = ProgressJevSystemOneClient(api_key="mock-key", http_client=http_client)
        with pytest.raises(FrameworkError):
            await client.system_one({}, {"execution_quality": build_jev_question()}, request_timeout=0.2)
    assert calls == 1
    assert "private-provider-response" not in json.dumps(events)
    terminal = [event for event in events if event["event"] == "terminal"][0]
    assert terminal["outcome"] == "error"
    assert any("ValidationError" in node["type"] for node in terminal["exception_chain"])


@pytest.mark.asyncio
async def test_jev_score_retry_does_not_generate_reference_again(events, monkeypatch):
    from openjiuwen.harness.moa import JevConfig, MoAConfig
    from openjiuwen.harness.moa.consultation import prepare_reference
    from openjiuwen.harness.moa.state import MoAState
    from openjiuwen.core.foundation.llm.schema.message import UserMessage

    requests = []
    reference_calls = 0

    async def reference(messages, *, tools):
        nonlocal reference_calls
        reference_calls += 1
        return SimpleNamespace(content="candidate")

    async def transport(request):
        requests.append(request.content)
        if len(requests) < 3:
            raise httpx.ConnectError("connection failed", request=request)
        return httpx.Response(200, json={"model": "test", "usage": {"input_tokens": 0, "output_tokens": 0}, "answers": {"reference-1": {
            "type": "score", "score": 1.8, "confidence": 0.9,
            "legend": {"0": "low", "1": "medium", "2": "high"},
            "probabilities": {"0": 0.0, "1": 0.2, "2": 0.8},
        }}}, request=request)

    monkeypatch.setattr(jev_diagnostics, "retry_delay", lambda _error, _attempt: (0, "test"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http_client:
        client = ProgressJevSystemOneClient(api_key="mock-key", http_client=http_client)
        config = MoAConfig(reference_models=(_model(reference),), mode="jev_routed",
                           jev=JevConfig(client=client, timeout=0.3))
        state = MoAState(problem="task")
        result = await prepare_reference(config, state, [UserMessage(content="task")], None)
    assert reference_calls == 1 and len(requests) == 3 and len(set(requests)) == 1
    assert state.reference_calls == 1 and state.proposal_score_calls == 1
    assert result.scoring_failure_count == 0 and result.sources[0].text == "candidate"


@pytest.mark.asyncio
async def test_jev_deadline_and_cancel_propagate_once(events, monkeypatch):
    calls = 0

    # The first attempt must end before the deadline and the second must not, on any
    # runner: a loaded CI worker with coverage on can spend tens of milliseconds
    # before the first attempt starts, so the margin is 100 ms rather than 15.
    async def invoke(**kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.2)
        raise httpx.ConnectError("transient")

    monkeypatch.setattr(jev_diagnostics, "retry_delay", lambda _error, _attempt: (0, "test"))
    with pytest.raises(TimeoutError):
        await jev_diagnostics.invoke_jev(invoke, {}, {}, model=None, request_timeout=0.3,
                                         max_attempts=3, default_timeout=30)
    assert calls == 2
    assert [event for event in events if event["event"] == "terminal"][0]["outcome"] == "deadline_exceeded"
    events.clear()
    entered = asyncio.Event()

    async def wait_forever(**kwargs):
        entered.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(jev_diagnostics.invoke_jev(
        wait_forever, {}, {}, model=None, request_timeout=1, max_attempts=3, default_timeout=30,
    ))
    await entered.wait()
    task.cancel("user cancelled")
    with pytest.raises(asyncio.CancelledError, match="user cancelled"):
        await task
    terminal = [event for event in events if event["event"] == "terminal"]
    assert len(terminal) == 1 and terminal[0]["outcome"] == "cancelled"


@pytest.mark.asyncio
async def test_nonempty_truncated_response_and_diagnostic_failure_preserve_result(events, monkeypatch):
    response = SimpleNamespace(content="private partial text", provider_metadata={"stop_reason": "max_tokens"})

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        return response

    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response
    terminal = [event for event in events if event["event"] == "terminal"][0]
    assert terminal["outcome"] == "success" and terminal["output_limit_reached"] is True

    original_get_logger = reference_diagnostics.LogManager.get_logger

    def broken_logger(name):
        if name in {"moa_reference", "moa_jev"}:
            raise RuntimeError("logger unavailable")
        return original_get_logger(name)

    monkeypatch.setattr(reference_diagnostics.LogManager, "get_logger", broken_logger)
    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response

    async def jev(**kwargs):
        return response

    assert await jev_diagnostics.invoke_jev(jev, {}, {}, model=None, request_timeout=0.2,
                                            max_attempts=3, default_timeout=30) is response


@pytest.mark.parametrize("message", ["403 Forbidden", "407 Proxy Authentication Required", "unknown proxy error"])
def test_unknown_or_denied_proxy_errors_are_not_transient(message):
    error = httpx.ProxyError(message)
    error.__cause__ = httpx.ConnectError("nested connection failure")
    assert moa_retry.retry_reason(error, jev=True) is None


@pytest.mark.asyncio
async def test_reference_attempt_observations_do_not_leak_from_previous_attempt(events):
    from openjiuwen.core.foundation.llm.call_scope import LlmCallScope

    calls = 0

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        nonlocal calls
        calls += 1
        if calls == 1:
            with LlmCallScope("first-provider-id"):
                await tracer_record_data(llm_params={"model": "first-model", "max_tokens": max_tokens})
                await tracer_record_data(llm_response=SimpleNamespace(
                    content="partial", usage_metadata={"output_tokens": 7},
                    provider_metadata={"stop_reason": "max_tokens"}, reasoning_content="private reasoning",
                ))
            raise _http_error(429)
        raise _http_error(400)

    with pytest.raises(httpx.HTTPStatusError):
        await ReferenceProgressModel(_model(invoke)).invoke([])
    terminal = [event for event in events if event["event"] == "terminal"][0]
    assert calls == 2 and terminal["provider_call_id"] is None and terminal["actual_parameters"] is None
    assert terminal["usage"]["output_tokens"] is None and terminal["stop_reason"] is None
    assert terminal["content_length"] is None and terminal["reasoning_length"] is None
    assert terminal["availability"]["usage"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_on", [1, 2])
async def test_diagnostic_uuid_failure_preserves_result_and_original_error(events, monkeypatch, failure_on):
    actual_uuid = reference_diagnostics.uuid4
    count = 0

    def fail_uuid():
        nonlocal count
        count += 1
        if count == failure_on:
            raise ValueError("diagnostic UUID failed")
        return actual_uuid()

    monkeypatch.setattr(reference_diagnostics, "uuid4", fail_uuid)
    response = SimpleNamespace(content="answer")

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        return response

    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response
    count = 0
    original = ValueError("original error")

    async def failed(messages, *, tools, max_tokens, tracer_record_data):
        raise original

    with pytest.raises(ValueError) as caught:
        await ReferenceProgressModel(_model(failed)).invoke([])
    assert caught.value is original
    count = 0
    monkeypatch.setattr(jev_diagnostics, "uuid4", fail_uuid)

    async def jev(**kwargs):
        return response

    assert await jev_diagnostics.invoke_jev(jev, {}, {}, model=None, request_timeout=0.2,
                                            max_attempts=3, default_timeout=30) is response
    count = 0

    async def jev_failed(**kwargs):
        raise original

    with pytest.raises(ValueError) as caught:
        await jev_diagnostics.invoke_jev(jev_failed, {}, {}, model=None, request_timeout=0.2,
                                        max_attempts=3, default_timeout=30)
    assert caught.value is original


@pytest.mark.asyncio
async def test_native_core_anthropic_parser_exposes_blocks_in_metadata(events):
    from anthropic.types import Message, TextBlock, ThinkingBlock, Usage
    from openjiuwen.core.foundation.llm.model_clients.anthropic_model_client import AnthropicModelClient

    native = object.__new__(AnthropicModelClient)
    native.model_config = SimpleNamespace(model_name="mock-model")
    response = await native._parse_response(Message(
        id="mock-message", model="mock-model", role="assistant", type="message", stop_reason="max_tokens",
        content=[ThinkingBlock(type="thinking", thinking="private-native-reasoning", signature="private-signature"),
                 TextBlock(type="text", text="native text")], usage=Usage(input_tokens=7, output_tokens=20),
    ))
    assert "anthropic_content_blocks" in response.metadata
    assert "anthropic_content_blocks" not in response.provider_metadata

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        return response

    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response
    terminal = [event for event in events if event["event"] == "terminal"][0]
    assert terminal["stop_reason"] == "max_tokens" and terminal["output_limit_reached"] is True
    assert [block["type"] for block in terminal["response_blocks"]] == ["thinking", "text"]
    assert terminal["response_blocks"][0]["thinking_length"] == len("private-native-reasoning")
    assert "private-native-reasoning" not in json.dumps(events) and "private-signature" not in json.dumps(events)


@pytest.mark.asyncio
async def test_new_diagnostics_survive_real_file_logger(tmp_path, monkeypatch):
    from openjiuwen.core.common.logging.default.default_impl import DefaultLogger

    loggers = {
        name: DefaultLogger(name, {"level": "INFO", "output": ["file"],
                                   "log_file": str(tmp_path / (name + ".log")),
                                   "structured_output_format": "json"})
        for name in ["moa_reference", "moa_jev"]
    }
    original_get_logger = reference_diagnostics.LogManager.get_logger
    monkeypatch.setattr(
        reference_diagnostics.LogManager, "get_logger",
        lambda name: loggers[name] if name in loggers else original_get_logger(name),
    )
    response = SimpleNamespace(content="", reasoning_content="private thinking",
                               provider_metadata={"stop_reason": "max_tokens"},
                               metadata={"anthropic_content_blocks": [{"type": "thinking", "thinking": "private thinking",
                                                                        "signature": "private signature"}]})
    reference_calls = 0

    async def reference(messages, *, tools, max_tokens, tracer_record_data):
        nonlocal reference_calls
        reference_calls += 1
        await tracer_record_data(llm_params={"max_tokens": max_tokens})
        if reference_calls == 1:
            raise _http_error(429)
        return response

    calls = 0

    async def jev(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("transient connection failure")
        return object()

    monkeypatch.setattr(jev_diagnostics, "retry_delay", lambda _error, _attempt: (0, "test"))
    try:
        await ReferenceProgressModel(_model(reference)).invoke([])
        await jev_diagnostics.invoke_jev(jev, {"private": "request-body"}, {"reference-1": {}}, model=None,
                                        request_timeout=0.2, max_attempts=3, default_timeout=30)
    finally:
        for logger in loggers.values():
            logger.close()
    for name in loggers:
        text = (tmp_path / (name + ".log")).read_text()
        for private in ["private thinking", "private signature", "request-body"]:
            assert private not in text
        events = [json.loads(line[line.index("{"):])["metadata"] for line in text.splitlines()]
        terminal = [event for event in events if event["event"] == "terminal"]
        assert len(terminal) == 1
        if name == "moa_reference":
            assert reference_calls == 2 and terminal[0]["attempt_count"] == 2
            failed = [event for event in events if event["event"] == "attempt_terminal" and event["outcome"] == "error"]
            assert len(failed) == 1 and failed[0]["http_status"] == 429
            assert failed[0]["availability"]["http_status"] is True
            assert "http_status" in failed[0]["available_fields"]
            assert "http_status" not in failed[0]["missing_fields"]
            assert terminal[0]["availability"]["http_status"] is False
            assert "http_status" in terminal[0]["missing_fields"]
            assert terminal[0]["stop_reason"] == "max_tokens"
            assert terminal[0]["actual_parameters"]["output_limit"] == 64000
            assert terminal[0]["response_blocks"][0]["thinking_length"] == len("private thinking")
        else:
            assert terminal[0]["attempt_count"] == 2
            assert [event for event in events if event["event"] == "attempt_terminal"][0]["exception_chain"][0]["type"] == "httpx.ConnectError"


@pytest.mark.asyncio
async def test_core_consult_context_reaches_same_reference_call_log(events, monkeypatch):
    from openjiuwen.core.foundation.llm import AssistantMessage
    from openjiuwen.harness.moa import MoAConfig, ReferenceContextSnapshot, get_current_reference_context
    from openjiuwen.harness.moa.consultation import consult
    from jiuwenswarm.server.runtime.reference_context import ConversationReferenceContextBuilder

    monkeypatch.setattr(ConversationReferenceContextBuilder, "_counter_for", lambda *_: None)
    requests = []

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        requests.append(messages)
        return SimpleNamespace(content="x" * 25000, provider_metadata={"stop_reason": "end_turn"})

    model = SimpleNamespace(invoke=invoke, model_config=SimpleNamespace(context_window=256000, model_name="reference"),
                            model_client_config=SimpleNamespace(client_provider="test"))
    wrapper = ReferenceProgressModel(model)
    builder = ConversationReferenceContextBuilder()
    snapshot = ReferenceContextSnapshot(
        snapshot_id="frozen-safe-id", messages=(AssistantMessage(content="private-evidence"),),
        user_input="private-original-issue", question="private-question", epoch=1,
        origin=("run", 1), target=("run", 2), invoke_id="safe-invoke",
    )
    config = MoAConfig(reference_models=(wrapper,), reference_context_builder=builder)
    result = await consult(config, [], snapshot=snapshot, policy_key=builder.cache_key)
    assert len(result.sources[0].text) == 12000
    assert "private-original-issue" in requests[0][1].content and "private-question" in requests[0][1].content
    terminal = [event for event in events if event["event"] == "terminal"][0]
    context = terminal["reference_context"]
    assert context["snapshot_id"] == "frozen-safe-id" and context["question_present"] is True
    assert context["output_reserve"] == 64000 and context["input_count_after"] <= context["input_budget"]
    assert terminal["content_length"] == 25000
    assert get_current_reference_context() is None
    assert "private-original-issue" not in json.dumps(events) and "private-question" not in json.dumps(events)
