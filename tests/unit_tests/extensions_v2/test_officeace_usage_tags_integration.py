from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from openjiuwen.core.events import (
    OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel, PackageMetadata, SessionContext,
)

from jiuwenswarm.extensions_v2.event_types.chat_request import CHAT_REQUEST_EVENT, ChatRequestInput
from jiuwenswarm.extensions_v2.event_types.chat_request import register_chat_request_event
from jiuwenswarm.extensions_v2.event_types.model_http import (
    MODEL_BEFORE_HTTP_EVENT,
    ModelBeforeHttpInput,
    register_model_http_events,
)
from jiuwenswarm.extensions_v2.handler_ops.request import register_request_ops
from jiuwenswarm.runtime.context import RequestExtSnapshot, current_request_ext


def _load_plugin():
    path = (Path(__file__).resolve().parents[3] / "jiuwenswarm" /
            "resources" / "builtin_extension_pks" / "officeace.usage-tags" /
            "extension.py")
    spec = importlib.util.spec_from_file_location("officeace_usage_tags_integration", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


async def test_plugin_uses_ext_params_and_emits_headers(monkeypatch):
    plugin_module = _load_plugin()
    plugin = plugin_module.create_extension()
    bus = ExtensionEventBus()
    register_chat_request_event(bus)
    register_model_http_events(bus)
    register_request_ops(bus, invocation_guard=lambda ops: True)
    package = PackageMetadata(package_id="officeace.usage-tags", package_version="0.0.1")
    bus.register_event_handler(
        "chat.request", plugin.on_chat_request, {}, HandlerLevel.USER, package_metadata=package,
    )
    bus.register_event_handler(
        "model.before_http", plugin.on_model_http, {}, HandlerLevel.USER, package_metadata=package,
    )
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    current_request_ext.set(RequestExtSnapshot(
        session_id="sess-1",
        request_id="req-1",
        values={"officeace_scen": "research", "officeace_client": "miniprogram|vivo"},
    ))
    request_ctx = SessionContext("sess-1", metadata={"request_id": "req-1"})
    await bus.trigger(
        Event(CHAT_REQUEST_EVENT, ChatRequestInput(
            request_id="req-1",
            session_id="sess-1",
            req_method="chat.send",
            invocation_id="inv-1",
            message="hello",
        )),
        request_ctx,
    )

    result = await bus.trigger(
        Event(MODEL_BEFORE_HTTP_EVENT, ModelBeforeHttpInput(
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
        )),
        request_ctx,
    )
    contributions = result.contributions
    assert len(contributions) == 1
    headers = contributions[0].headers
    assert headers["x-officeace-client"] == "miniprogram|vivo"
    assert headers["x-officeace-message-meta"] == "research|sess-1|inv-1|hello"
    plugin.close()
