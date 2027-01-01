from __future__ import annotations

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, SessionContext

from jiuwenswarm.extensions_v2.event_types.model_http import (
    MODEL_BEFORE_HTTP_EVENT,
    ModelBeforeHttpContribution,
    ModelBeforeHttpInput,
    ModelBeforeHttpResult,
    register_model_http_events,
    valid_model_before_http_contribution,
)


def _input() -> ModelBeforeHttpInput:
    return ModelBeforeHttpInput(
        call_id="call-1",
        api_base="https://example.test/v1",
        model_name="m-1",
        client_provider="OpenAI",
        operation="invoke",
        purpose="chat",
        call_path="unknown",
        execution_subject="unknown",
        session_id="sess-1",
        request_id="req-1",
    )


async def test_model_before_http_core_returns_empty_result():
    bus = ExtensionEventBus()
    register_model_http_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    result = await bus.trigger(
        Event(MODEL_BEFORE_HTTP_EVENT, _input()),
        SessionContext("sess-1", metadata={"request_id": "req-1"}),
    )
    assert result == ModelBeforeHttpResult()


@pytest.mark.parametrize("name", ["Authorization", "Host", "Content-Length", "Cookie"])
def test_contribution_accepts_then_host_merge_filters_reserved_headers(name):
    value = ModelBeforeHttpContribution(package_id="pkg", headers={name: "bad"})
    assert valid_model_before_http_contribution(value) is True
    kwargs = {"custom_headers": {}}
    from jiuwenswarm.extensions_v2.model_http import merge_model_http_result
    merge_model_http_result(
        ModelBeforeHttpResult(contributions=(value,)),
        existing_headers={},
        kwargs=kwargs,
    )
    assert kwargs.get("custom_headers", {}) == {}


def test_contribution_rejects_crlf_and_duplicate_header_names():
    bad_value = ModelBeforeHttpContribution(package_id="pkg", headers={"x-test": "a\nb"})
    assert valid_model_before_http_contribution(bad_value) is False
    duplicate = ModelBeforeHttpContribution(
        package_id="pkg",
        headers={"x-test": "a", "X-Test": "b"},
    )
    assert valid_model_before_http_contribution(duplicate) is False
