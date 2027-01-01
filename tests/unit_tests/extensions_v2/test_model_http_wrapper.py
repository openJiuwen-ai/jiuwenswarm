from __future__ import annotations

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, ExtensionEventBus, Event, HandlerLevel

from jiuwenswarm.extensions_v2.event_types.model_http import (
    ModelBeforeHttpContribution,
    ModelBeforeHttpResult,
    register_model_http_events,
)
from jiuwenswarm.extensions_v2 import model_http
from jiuwenswarm.extensions_v2.event_types.model_http import MODEL_BEFORE_HTTP_EVENT
from jiuwenswarm.extensions_v2.event_types.model_http import ModelBeforeHttpInput
from jiuwenswarm.runtime.context import (
    RequestExtSnapshot, current_chat_params, current_request_ext,
)
from jiuwenswarm.common.schema.chat_params import ChatParamsSnapshot, encode_chat_params


class _FakeClient:
    model_client_config = type("Cfg", (), {
        "api_base": "https://example.test/v1",
        "client_provider": "OpenAI",
    })()
    model_config = type("ModelCfg", (), {"model_name": "m-1"})()

    async def invoke(self, **kwargs):
        return kwargs


class _FakeClientFallback(_FakeClient):
    async def invoke(self, **kwargs):
        return kwargs


async def test_wrapper_triggers_before_http_and_passes_headers(monkeypatch):
    bus = ExtensionEventBus()
    register_model_http_events(bus)

    async def handler(event, ops, next_handler):
        assert isinstance(event.event_input, ModelBeforeHttpInput)
        return ModelBeforeHttpResult(contributions=(
            ModelBeforeHttpContribution(
                package_id="officeace.usage-tags",
                headers={"x-officeace-client": "pc"},
            ),
        ))

    bus.register_event_handler(MODEL_BEFORE_HTTP_EVENT, handler, {}, HandlerLevel.USER)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(model_http, "get_extension_bus", lambda: bus, raising=False)
    # get_extension_bus is imported lazily from assembly.
    import jiuwenswarm.extensions_v2.assembly as assembly
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    snapshot = ChatParamsSnapshot(
        request_id="req-1", session_id="sess-1", channel_id="web",
        _encoded=encode_chat_params({}),
    )
    token = current_chat_params.set(snapshot)
    try:
        client = _FakeClient()
        result = model_http._wrap_client_method(_FakeClient, "invoke")
        assert result is True
        call_kwargs = await client.invoke(custom_headers={"x-existing": "1"})
        assert call_kwargs["custom_headers"] == {
            "x-existing": "1",
            "x-officeace-client": "pc",
        }
    finally:
        current_chat_params.reset(token)


async def test_wrapper_scope_falls_back_to_request_ext_snapshot(monkeypatch):
    bus = ExtensionEventBus()
    register_model_http_events(bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append((event.event_input.session_id, event.event_input.request_id))
        return ModelBeforeHttpResult()

    bus.register_event_handler(MODEL_BEFORE_HTTP_EVENT, handler, {}, HandlerLevel.USER)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    import jiuwenswarm.extensions_v2.assembly as assembly
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    token = current_request_ext.set(RequestExtSnapshot(
        session_id="sess-ext", request_id="req-ext", values={},
    ))
    try:
        model_http._wrap_client_method(_FakeClientFallback, "invoke")
        await _FakeClientFallback().invoke()
        assert seen == [("sess-ext", "req-ext")]
    finally:
        current_request_ext.reset(token)
