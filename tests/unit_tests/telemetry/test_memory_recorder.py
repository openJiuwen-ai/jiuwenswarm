# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from openjiuwen.extensions.observability.request_context import (
    RequestSnapshot,
    use_request,
)
from openjiuwen.extensions.observability.semconv import (
    OJ_AGENT_MODE,
    OJ_REQUEST_ID,
    OJ_SESSION_ID,
)
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from jiuwenswarm.telemetry import recorder as recorder_module
from jiuwenswarm.telemetry.recorder import TraceRecorder


@pytest.fixture
def env(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(recorder_module, "get_tracer", provider.get_tracer)
    tracer = provider.get_tracer("test")
    root = tracer.start_span(
        "root",
        attributes={
            OJ_REQUEST_ID: "req-root",
            OJ_SESSION_ID: "sess-1",
            OJ_AGENT_MODE: "mode-a",
        },
    )
    tool = tracer.start_span("tool", context=trace.set_span_in_context(root))
    assert tool.parent.span_id == root.get_span_context().span_id
    snapshot = RequestSnapshot.from_root(root)
    assert snapshot is not None
    yield SimpleNamespace(
        exporter=exporter,
        provider=provider,
        tracer=tracer,
        root=root,
        tool=tool,
        snapshot=snapshot,
    )
    tool.end()
    root.end()
    provider.shutdown()


@contextmanager
def active(env):
    recorder = TraceRecorder()
    with use_request(env.snapshot), trace.use_span(env.tool, end_on_exit=False):
        yield recorder


def _finished(env, name):
    return [span for span in env.exporter.get_finished_spans() if span.name == name]


def _span(env, name):
    found = _finished(env, name)
    assert len(found) == 1
    return found[0]


def _event_names(span):
    return [event.name for event in span.events]


def _exercise(recorder, name):
    with recorder.start_span(name, attributes={"x": 1}) as handle:
        handle.add_event("ignored")
        recorder.add_event("ignored")
    handle.end(attributes={"x": 2})


def test_start_span_handle_lifecycle_and_protected_attributes(env):
    with active(env) as recorder:
        base = trace.get_current_span()
        handle = recorder.start_span(
            "explicit", attributes={OJ_REQUEST_ID: "spoof", "query": "sensitive"}
        )
        assert trace.get_current_span() is base
        handle.end(attributes={OJ_REQUEST_ID: "spoof-end", "done": True})
        handle.end(attributes=None)
        assert trace.get_current_span() is base
        with recorder.start_span("scoped") as scoped:
            assert trace.get_current_span() is not base
            scoped.add_event("handle-event", attributes={"by": "handle"})
            recorder.add_event("recorder-event", attributes={"by": "recorder"})
        assert trace.get_current_span() is base
    explicit = _span(env, "explicit")
    assert explicit.parent.span_id == env.tool.get_span_context().span_id
    assert "query" not in explicit.attributes
    assert explicit.attributes["done"] is True
    assert explicit.attributes[OJ_REQUEST_ID] == "req-root"
    assert explicit.attributes[OJ_SESSION_ID] == "sess-1"
    assert explicit.attributes[OJ_AGENT_MODE] == "mode-a"
    scoped = _span(env, "scoped")
    assert _event_names(scoped) == ["handle-event", "recorder-event"]
    assert scoped.attributes[OJ_REQUEST_ID] == "req-root"


def test_nested_handles_route_events_to_the_right_span(env):
    with active(env) as recorder:
        base = trace.get_current_span()
        with recorder.start_span("outer") as outer:
            outer_current = trace.get_current_span()
            assert outer_current is not base
            with recorder.start_span("inner") as inner:
                assert (
                    trace.get_current_span() is not base
                    and trace.get_current_span() is not outer_current
                )
                outer.add_event("on-outer", attributes={"target": "outer"})
                inner.add_event("on-inner", attributes={"target": "inner"})
                recorder.add_event("on-current", attributes={"target": "current"})
            assert trace.get_current_span() is outer_current
            recorder.add_event("on-outer-current")
        assert trace.get_current_span() is base
    outer_span = _span(env, "outer")
    inner_span = _span(env, "inner")
    assert outer_span.parent.span_id == env.tool.get_span_context().span_id
    assert inner_span.parent.span_id == outer_span.context.span_id
    assert _event_names(outer_span) == ["on-outer", "on-outer-current"]
    assert _event_names(inner_span) == ["on-inner", "on-current"]


def test_repeated_end_and_events_after_end_are_ignored(env):
    with active(env) as recorder:
        base = trace.get_current_span()
        with recorder.start_span("ended") as handle:
            handle.add_event("before-end")
            handle.end(attributes={"final": True})
            handle.end()
            handle.add_event("after-end", attributes={"ignored": True})
            recorder.add_event("also-after", attributes={"ignored": True})
        assert trace.get_current_span() is base
    span = _span(env, "ended")
    assert span.attributes["final"] is True
    assert _event_names(span) == ["before-end"]


async def test_exception_and_cancellation_restore_current_and_reraise(env):
    with active(env) as recorder:
        base = trace.get_current_span()
        with pytest.raises(RuntimeError, match="boom"), recorder.start_span("boom"):
            assert trace.get_current_span() is not base
            raise RuntimeError("boom")
        assert trace.get_current_span() is base
        with pytest.raises(asyncio.CancelledError), recorder.start_span("cancelled"):
            assert trace.get_current_span() is not base
            raise asyncio.CancelledError()
        assert trace.get_current_span() is base
    for name in ("boom", "cancelled"):
        span = _span(env, name)
        assert span.parent.span_id == env.tool.get_span_context().span_id


def test_fail_open_for_invalid_request_and_creation_errors(env, monkeypatch):
    with trace.use_span(env.tool, end_on_exit=False):
        _exercise(TraceRecorder(), "no-request")
    assert not _finished(env, "no-request")
    dead = env.tracer.start_span("dead-root")
    invalid = RequestSnapshot.from_root(dead)
    dead.end()
    with use_request(invalid), trace.use_span(env.tool, end_on_exit=False):
        _exercise(TraceRecorder(), "invalid-request")
    assert not _finished(env, "invalid-request")

    class BrokenTracer:
        def start_span(self, *args, **kwargs):
            raise RuntimeError("start failed")

    monkeypatch.setattr(recorder_module, "get_tracer", lambda name: BrokenTracer())
    with use_request(env.snapshot), trace.use_span(env.tool, end_on_exit=False):
        _exercise(TraceRecorder(), "broken")
    assert not _finished(env, "broken")

    def broken_get_tracer(name):
        raise RuntimeError("factory failed")

    monkeypatch.setattr(recorder_module, "get_tracer", broken_get_tracer)
    with use_request(env.snapshot), trace.use_span(env.tool, end_on_exit=False):
        _exercise(TraceRecorder(), "no-tracer")
    assert not _finished(env, "no-tracer")


def test_invalid_attributes_do_not_break_and_request_id_is_protected(env):
    with active(env) as recorder:
        with recorder.start_span("bad-attrs", attributes=8) as handle:
            handle.add_event("bad-event", attributes=8)
            recorder.add_event("bad-recorder-event", attributes=8)
            handle.end(attributes=8)
        handle.end(attributes=8)
        with recorder.start_span(
            "spoof", attributes={OJ_REQUEST_ID: "spoof", "custom": 42}
        ) as scoped:
            scoped.add_event("ok", attributes={OJ_REQUEST_ID: "spoof"})
    assert not _finished(env, "bad-attrs")
    spoof = _span(env, "spoof")
    assert spoof.attributes[OJ_REQUEST_ID] == "req-root"
    assert spoof.attributes["custom"] == 42


def test_only_bounded_non_sensitive_measurements_are_exported(env):
    with active(env) as recorder, recorder.start_span("safe"):
        for _ in range(75):
            recorder.add_event(
                "recall",
                {
                    "count": 8,
                    "query": "private",
                    "records": ["private"],
                    "api_key": 1234,
                    "duration": float("nan"),
                    "secret": True,
                    "jiuwen.memory.outcome": "returned",
                },
            )
        recorder.add_event("x" * 120, {"count": 3})
    span = _span(env, "safe")
    assert len(span.events) == 64
    assert all(
        dict(e.attributes) == {"count": 8, "jiuwen.memory.outcome": "returned"}
        for e in span.events
    )


async def test_unbound_thread_never_writes_to_the_callers_span(env):
    with active(env) as recorder:
        await asyncio.get_running_loop().run_in_executor(
            None, recorder.add_event, "thread"
        )
        recorder.add_event("task")
    assert _event_names(env.tool) == ["task"]
