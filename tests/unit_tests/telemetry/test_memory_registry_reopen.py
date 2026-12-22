from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest
from openjiuwen.extensions.observability.config import ObservabilityConfig
from openjiuwen.extensions.observability.runtime import SafeSpanProcessor
from openjiuwen.extensions.observability.setup import (
    init_observability,
    shutdown_observability,
)
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from jiuwenswarm.agents.harness import observability_runtime
from jiuwenswarm.agents.harness.observability_runtime import (
    _attached_span_processors,
    ensure_span_registry_processor,
)
from jiuwenswarm.telemetry.span_registry import SpanRegistryProcessor

_SPAN_CONTEXT_MODULE = "openjiuwen.extensions.observability.span_context"
_NATIVE_MEMORY_SCOPE = "openjiuwen.harness.observability.rail.memory"

try:
    from openjiuwen.extensions.observability.span_context import MEMORY_TRACER_NAME
except ImportError:
    MEMORY_TRACER_NAME = _NATIVE_MEMORY_SCOPE

_REQUEST_ATTRIBUTES = {
    "openjiuwen.request.id": "r1",
    "openjiuwen.session.id": "s1",
    "openjiuwen.agent.mode": "chat",
}


@pytest.fixture
def host_provider() -> Iterator[TracerProvider]:
    provider = TracerProvider()
    yield provider
    provider.shutdown()


@pytest.fixture
def memory_tracer_name(monkeypatch: pytest.MonkeyPatch) -> str:
    try:
        module = importlib.import_module(_SPAN_CONTEXT_MODULE)
    except ImportError:
        module = ModuleType(_SPAN_CONTEXT_MODULE)
        monkeypatch.setitem(sys.modules, _SPAN_CONTEXT_MODULE, module)
    monkeypatch.setattr(
        module, "MEMORY_TRACER_NAME", MEMORY_TRACER_NAME, raising=False
    )
    return MEMORY_TRACER_NAME


def _live_registry_adapters() -> list[Any]:
    return [
        processor
        for processor in _attached_span_processors()
        if isinstance(
            getattr(processor, "_processor", processor), SpanRegistryProcessor
        )
        and not (
            isinstance(processor, SafeSpanProcessor) and processor._shutdown_called
        )
    ]


def _assert_memory_child_inherits(
    provider: TracerProvider, memory_tracer_name: str
) -> None:
    parent = provider.get_tracer("test").start_span(
        "tool.external_memory_search", attributes=_REQUEST_ATTRIBUTES
    )
    child = provider.get_tracer(memory_tracer_name).start_span(
        "vector_search", context=trace.set_span_in_context(parent)
    )

    assert child.attributes["openjiuwen.request.id"] == "r1"
    assert child.attributes["openjiuwen.session.id"] == "s1"
    assert child.attributes["openjiuwen.agent.mode"] == "chat"
    child.end()
    parent.end()


def test_registry_rebinds_after_shutdown_on_borrowed_provider(
    host_provider: TracerProvider,
    memory_tracer_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability_runtime, "_SPAN_REGISTRY", None, raising=False)
    config = ObservabilityConfig(service_name="memory-registry-reopen")
    shutdown_observability()
    try:
        init_observability(
            config, tracer_provider_override=host_provider, owns_provider=False
        )
        ensure_span_registry_processor(config)
        ensure_span_registry_processor(config)
        assert len(_live_registry_adapters()) == 1
        _assert_memory_child_inherits(host_provider, memory_tracer_name)

        shutdown_observability()

        init_observability(
            config, tracer_provider_override=host_provider, owns_provider=False
        )
        ensure_span_registry_processor(config)
        assert len(_live_registry_adapters()) == 1
        _assert_memory_child_inherits(host_provider, memory_tracer_name)
    finally:
        shutdown_observability()
