# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Reference diagnostics preserve results, cancellation, privacy and deadlines."""

import asyncio
from copy import deepcopy
import io
import json
import shutil
import tarfile
from types import SimpleNamespace

import httpx
import pytest

from openjiuwen.core.foundation.llm.call_scope import LlmCallScope

from jiuwenswarm.server.runtime import reference_diagnostics as diagnostics
from jiuwenswarm.server.runtime.moa_progress import ReferenceProgressModel


@pytest.fixture
def records(monkeypatch):
    recorded = []
    original_get_logger = diagnostics.LogManager.get_logger

    class Recorder:
        def info(self, _message, **fields):
            fields["status"] = fields["status"].value
            recorded.append(deepcopy(fields))

    monkeypatch.setattr(
        diagnostics.LogManager, "get_logger",
        lambda name: Recorder() if name == "moa_reference" else original_get_logger(name),
    )
    return recorded


def test_diagnostics_recorder_preserves_other_logger_namespaces(request):
    manager = diagnostics.LogManager
    ordinary = {name: manager.get_logger(name) for name in ("agent", "common", "llm")}
    request.getfixturevalue("records")
    assert all(manager.get_logger(name) is logger for name, logger in ordinary.items())


def _model(invoke):
    return SimpleNamespace(
        invoke=invoke,
        model_config=SimpleNamespace(model_name="configured-reference"),
        model_client_config=SimpleNamespace(
            client_provider="Anthropic", api_base="https://user:private@provider.test/api?key=private",
            timeout=360.0,
        ),
    )


def _metadata(records):
    logical = [record for record in records if record["metadata"]["event"] in {"start", "terminal"}]
    assert len(logical) == 2
    start, terminal = [record["metadata"] for record in logical]
    assert start["event"] == "start"
    assert terminal["event"] == "terminal"
    assert start["reference_call_id"] == terminal["reference_call_id"]
    return start, terminal


@pytest.mark.asyncio
async def test_success_records_actual_whitelist_and_usage(records):
    response = SimpleNamespace(content="private answer", usage_metadata={"input_tokens": 11, "output_tokens": 2})

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        with LlmCallScope("actual-provider-call"):
            await tracer_record_data(llm_params={
                "model": "actual-reference", "max_tokens": 8192,
                "thinking": {"type": "adaptive", "signature": "never-log-this"},
                "output_config": {"effort": "xhigh", "format": {"private": "never-log-this"}},
                "extra_headers": {"Authorization": "Bearer never-log-this"},
                "messages": [{"content": "never-log-this"}],
            })
            await tracer_record_data(llm_response=response)
        return response

    wrapper = ReferenceProgressModel(_model(invoke), reference_timeout=0.2, route_id="reference-route", model_id="ref")
    assert await wrapper.invoke(messages=[]) is response
    start, terminal = _metadata(records)
    assert start["actual_parameters"] is None
    assert records[0]["status"] == "pending"
    assert start["reference_budget_seconds"] == 0.2
    assert start["core_outer_budget_seconds"] == 5.2
    assert terminal["outcome"] == "success"
    assert terminal["provider_call_id"] == "actual-provider-call"
    assert terminal["configured_model"] == "configured-reference"
    assert terminal["actual_parameters"] == {
        "model": "actual-reference", "output_limit": 8192,
        "thinking_type": "adaptive", "thinking_budget": None, "output_effort": "xhigh",
    }
    assert terminal["configured_endpoint"] == "https://provider.test/api"
    assert terminal["configured_sdk_timeout"] == 360.0
    assert terminal["actual_sdk_timeout"] is None
    assert terminal["availability"]["actual_sdk_timeout"] is False
    assert terminal["usage"]["input_tokens"] == 11
    assert terminal["usage"]["total_tokens"] is None
    assert terminal["availability"]["usage_fields"] == ["input_tokens", "output_tokens"]
    assert terminal["content_length"] == len(response.content)
    rendered = json.dumps(records, default=str)
    assert "never-log-this" not in rendered
    assert "private answer" not in rendered
    assert "user:private" not in rendered
    assert "key=private" not in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["", "  ", None, []])
async def test_empty_result_and_missing_usage_are_not_invented(records, content):
    response = SimpleNamespace(content=content)

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        return response

    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response
    _, terminal = _metadata(records)
    assert terminal["outcome"] == "empty"
    assert all(value is None for value in terminal["usage"].values())
    assert terminal["availability"]["usage"] is False
    assert terminal["actual_parameters"] is None


@pytest.mark.asyncio
async def test_usage_metadata_defaults_are_not_claimed_as_observed(records):
    from openjiuwen.core.foundation.llm.schema.message import UsageMetadata

    usage = UsageMetadata(input_tokens=0, output_tokens=3, cache_read_tokens=2)

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        return SimpleNamespace(content="answer", usage_metadata=usage)

    await ReferenceProgressModel(_model(invoke)).invoke([])
    terminal = _metadata(records)[1]
    assert terminal["usage"]["input_tokens"] == 0
    assert terminal["usage"]["output_tokens"] == 3
    assert terminal["usage"]["cache_read_count"] == 2
    assert terminal["usage"]["reasoning_tokens"] is None
    assert terminal["usage"]["total_tokens"] is None
    assert "reasoning_tokens" not in terminal["availability"]["usage_fields"]


@pytest.mark.asyncio
async def test_nested_connection_error_is_preserved_and_redacted(records):
    request = httpx.Request("POST", "https://user:password@provider.test/v1/messages?token=url-secret")
    cause = httpx.ConnectError(
        'Authorization: Bearer bearer-secret-value api_key=api-secret {"password":"json-secret"} '
        'https://user:password@provider.test/v1/messages?token=url-secret', request=request,
    )
    original = RuntimeError("provider failed")
    original.__cause__ = cause

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        raise original

    with pytest.raises(RuntimeError) as caught:
        await ReferenceProgressModel(_model(invoke), transient_max_attempts=1).invoke([])
    assert caught.value is original
    _, terminal = _metadata(records)
    assert terminal["outcome"] == "connection_error"
    assert terminal["exception_type"] == "builtins.RuntimeError"
    assert terminal["exception_chain"][1]["type"] == "httpx.ConnectError"
    assert terminal["request_url"] == "https://provider.test/v1/messages"
    assert terminal["http_status"] is None
    assert records[-1]["status"] == "failure"
    rendered = json.dumps(records, default=str)
    for secret in ["bearer-secret-value", "api-secret", "json-secret", "url-secret", "user:password"]:
        assert secret not in rendered
    assert len(terminal["stacktrace"]) <= 4096


@pytest.mark.asyncio
async def test_http_error_keeps_known_status_without_headers(records):
    request = httpx.Request("POST", "https://provider.test/v1/messages?key=hidden")
    response = httpx.Response(429, request=request, text="unique-response-body-sentinel")
    original = httpx.HTTPStatusError(
        'request messages: unique-prompt-sentinel response: unique-response-body-sentinel',
        request=request, response=response,
    )

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        raise original

    with pytest.raises(httpx.HTTPStatusError) as caught:
        await ReferenceProgressModel(_model(invoke), transient_max_attempts=1).invoke([])
    assert caught.value is original
    _, terminal = _metadata(records)
    assert terminal["outcome"] == "http_error"
    assert terminal["http_status"] == 429
    assert terminal["availability"]["http_status"] is True
    assert terminal["request_url"] == "https://provider.test/v1/messages"
    rendered = json.dumps(records, default=str)
    assert "unique-prompt-sentinel" not in rendered
    assert "unique-response-body-sentinel" not in rendered


@pytest.mark.asyncio
async def test_deepest_http_payload_masks_all_ancestor_messages(records):
    request = httpx.Request("POST", "https://provider.test/v1/messages")
    deepest = httpx.HTTPStatusError(
        "deep-response-sentinel", request=request, response=httpx.Response(400, request=request),
    )
    transport = httpx.ConnectError("safe transport diagnostic", request=request)
    deepest.__cause__ = transport
    middle = RuntimeError("middle wrapper echoes deep-response-sentinel")
    middle.__cause__ = deepest
    outer_http = httpx.HTTPStatusError(
        "outer-response-sentinel", request=request, response=httpx.Response(500, request=request),
    )
    outer_http.__cause__ = middle
    original = RuntimeError("root echoes outer-response-sentinel")
    original.__cause__ = outer_http

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        raise original

    with pytest.raises(RuntimeError) as caught:
        await ReferenceProgressModel(_model(invoke)).invoke([])
    assert caught.value is original
    terminal = _metadata(records)[1]
    assert terminal["outcome"] == "http_error"
    assert terminal["exception_chain"][-1]["message"] == "safe transport diagnostic"
    rendered = json.dumps(records, default=str)
    assert "deep-response-sentinel" not in rendered
    assert "outer-response-sentinel" not in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize("extraction", ["error", "response"])
async def test_extraction_failure_still_emits_one_terminal(records, monkeypatch, extraction):
    def fail_extraction(*args):
        raise ValueError("diagnostic extraction failed")

    original = ValueError("original provider error")
    response = SimpleNamespace(content="answer")
    if extraction == "error":
        monkeypatch.setattr(diagnostics, "_error_details", fail_extraction)
    else:
        monkeypatch.setattr(diagnostics._ReferenceCall, "capture_response", fail_extraction)

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        if extraction == "error":
            raise original
        return response

    wrapper = ReferenceProgressModel(_model(invoke))
    if extraction == "error":
        with pytest.raises(ValueError) as caught:
            await wrapper.invoke([])
        assert caught.value is original
    else:
        assert await wrapper.invoke([]) is response
    terminal = _metadata(records)[1]
    assert terminal["outcome"] == ("other_error" if extraction == "error" else "success")


@pytest.mark.asyncio
async def test_owned_deadline_and_provider_timeout_remain_distinct(records):
    async def wait_forever(messages, *, tools, max_tokens, tracer_record_data):
        await asyncio.Event().wait()

    with pytest.raises(TimeoutError):
        await ReferenceProgressModel(_model(wait_forever), reference_timeout=0.01).invoke([])
    _, terminal = _metadata(records)
    assert terminal["outcome"] == "deadline_exceeded"
    assert records[-1]["status"] == "timeout"
    records.clear()
    original = TimeoutError("provider timeout")

    async def provider_timeout(messages, *, tools, max_tokens, tracer_record_data):
        raise original

    with pytest.raises(TimeoutError) as caught:
        await ReferenceProgressModel(_model(provider_timeout), reference_timeout=1).invoke([])
    assert caught.value is original
    assert _metadata(records)[1]["outcome"] == "provider_timeout"


@pytest.mark.asyncio
async def test_provider_timeout_in_nested_cause_is_not_owned_deadline(records):
    original = RuntimeError("provider wrapper")
    original.__cause__ = httpx.ReadTimeout("upstream read timed out")

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        raise original

    with pytest.raises(RuntimeError) as caught:
        await ReferenceProgressModel(_model(invoke)).invoke([])
    assert caught.value is original
    assert _metadata(records)[1]["outcome"] == "provider_timeout"


@pytest.mark.asyncio
async def test_diagnostic_initialization_failure_preserves_call_deadline_and_error(monkeypatch):
    def fail_initialization(*args, **kwargs):
        raise ValueError("diagnostic initialization failed")

    monkeypatch.setattr(diagnostics, "_ReferenceCall", fail_initialization)
    response = SimpleNamespace(content="answer")

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        await tracer_record_data(llm_params={"model": "reference"})
        return response

    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response
    original = ValueError("original provider error")

    async def fail(messages, *, tools, max_tokens, tracer_record_data):
        raise original

    with pytest.raises(ValueError) as caught:
        await ReferenceProgressModel(_model(fail)).invoke([])
    assert caught.value is original

    async def wait_forever(messages, *, tools, max_tokens, tracer_record_data):
        await asyncio.Event().wait()

    with pytest.raises(TimeoutError):
        await ReferenceProgressModel(_model(wait_forever), reference_timeout=0.01).invoke([])


@pytest.mark.asyncio
async def test_field_formatting_failure_does_not_change_model_result(records, monkeypatch):
    def fail_formatting(_value):
        raise ValueError("formatting failed")

    monkeypatch.setattr(diagnostics, "_sanitize_log_text", fail_formatting)
    response = SimpleNamespace(content="answer")

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        await tracer_record_data(llm_params={"model": "reference"})
        return response

    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response
    assert _metadata(records)[1]["outcome"] == "success"


@pytest.mark.asyncio
async def test_external_cancellation_is_preserved(records):
    entered = asyncio.Event()

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        entered.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(ReferenceProgressModel(_model(invoke), reference_timeout=1).invoke([]))
    await entered.wait()
    task.cancel("user cancellation")
    with pytest.raises(asyncio.CancelledError, match="user cancellation"):
        await task
    _, terminal = _metadata(records)
    assert terminal["outcome"] == "cancelled"
    assert records[-1]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_logging_and_tracing_failures_do_not_change_result_or_error(monkeypatch):
    original_get_logger = diagnostics.LogManager.get_logger

    def broken_logger(name):
        if name == "moa_reference":
            raise ValueError("logging unavailable")
        return original_get_logger(name)

    async def broken_trace(self, *, llm_params=None, llm_response=None):
        raise ValueError("tracing unavailable")

    monkeypatch.setattr(diagnostics.LogManager, "get_logger", broken_logger)
    monkeypatch.setattr(diagnostics._ReferenceCall, "trace", broken_trace)
    response = SimpleNamespace(content="answer")

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        await tracer_record_data(llm_params={"model": "reference"})
        return response

    assert await ReferenceProgressModel(_model(invoke)).invoke([]) is response
    original = ValueError("original provider error")

    async def fail(messages, *, tools, max_tokens, tracer_record_data):
        await tracer_record_data(llm_params={"model": "reference"})
        raise original

    with pytest.raises(ValueError) as caught:
        await ReferenceProgressModel(_model(fail)).invoke([])
    assert caught.value is original


@pytest.mark.asyncio
async def test_concurrent_calls_keep_ids_and_parameters_separate(records):
    entered = 0
    ready = asyncio.Event()

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        nonlocal entered
        label = messages[0]
        with LlmCallScope(f"provider-{label}"):
            await tracer_record_data(llm_params={"model": label})
            entered += 1
            if entered == 2:
                ready.set()
            await ready.wait()
        return SimpleNamespace(content=label)

    wrapper = ReferenceProgressModel(_model(invoke))
    results = await asyncio.gather(wrapper.invoke(["first"]), wrapper.invoke(["second"]))
    assert [response.content for response in results] == ["first", "second"]
    terminals = [entry["metadata"] for entry in records if entry["metadata"]["event"] == "terminal"]
    assert len(terminals) == 2
    assert len({entry["reference_call_id"] for entry in terminals}) == 2
    assert {(entry["provider_call_id"], entry["actual_parameters"]["model"]) for entry in terminals} == {
        ("provider-first", "first"), ("provider-second", "second"),
    }
    for terminal in terminals:
        assert sum(entry["metadata"]["reference_call_id"] == terminal["reference_call_id"] for entry in records) == 4


@pytest.mark.asyncio
async def test_reference_log_is_written_and_preserved_by_snapshot_archive(tmp_path, monkeypatch):
    from openjiuwen.core.common.logging.default.default_impl import DefaultLogger

    logs = tmp_path / "home" / ".jiuwenswarm" / "logs"
    logfile = logs / "moa_reference.log"
    logger = DefaultLogger("moa_reference", {
        "level": "INFO", "output": ["file"], "log_file": str(logfile), "structured_output_format": "json",
    })
    original_get_logger = diagnostics.LogManager.get_logger
    monkeypatch.setattr(
        diagnostics.LogManager, "get_logger",
        lambda name: logger if name == "moa_reference" else original_get_logger(name),
    )

    async def invoke(messages, *, tools, max_tokens, tracer_record_data):
        await tracer_record_data(llm_params={"model": "reference", "max_tokens": 8192})
        return SimpleNamespace(content="not stored", usage_metadata={"input_tokens": 7})

    try:
        await ReferenceProgressModel(_model(invoke)).invoke([])
    finally:
        logger.close()
    assert logfile.is_file()
    contents = logfile.read_bytes()
    text = contents.decode("utf-8")
    events = [json.loads(line[line.index("{"):]) for line in text.splitlines()]
    assert [event["metadata"]["event"] for event in events] == ["start", "attempt_start", "attempt_terminal", "terminal"]
    assert "actual_parameters" in events[0]["metadata"]["missing_fields"]
    assert events[-1]["metadata"]["actual_parameters"]["output_limit"] == 8192
    assert events[-1]["metadata"]["parameter_sources"]["output_limit"] == "llm_params.max_tokens"
    usage_sources = {item["field"]: item["source"] for item in events[-1]["metadata"]["usage_sources"]}
    assert usage_sources == {
        "input_tokens": "usage_metadata.input_tokens",
        "output_tokens": "usage_metadata.output_tokens",
        "total_tokens": "usage_metadata.total_tokens",
        "cache_read_count": "usage_metadata.cache_read_tokens",
        "cache_creation_count": "usage_metadata.cache_creation_input_tokens",
        "reasoning_tokens": "usage_metadata.reasoning_tokens",
    }
    assert events[-1]["metadata"]["usage"]["input_tokens"] == 7
    assert "output_tokens" not in events[-1]["metadata"]["availability"]["usage_fields"]
    assert "not stored" not in text
    destination = tmp_path / "results" / "case" / ".jiuwenswarm"
    shutil.copytree(logs.parent, destination)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        archive.add(tmp_path / "results", arcname="results")
    buffer.seek(0)
    with tarfile.open(fileobj=buffer) as archive:
        archived = archive.extractfile("results/case/.jiuwenswarm/logs/moa_reference.log")
        assert archived.read() == contents
