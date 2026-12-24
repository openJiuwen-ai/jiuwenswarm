# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for ``ops.model.list()`` and trusted ``auth_session`` propagation."""

from __future__ import annotations

import asyncio
import gc
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from agent_gateway.auth.model_catalog import LOGIN_MODEL_SOURCE
from e2a.constants import E2A_AUTH_SESSION_PARAM_KEY
from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE

from jiuwenswarm.common import browser_config, config as config_mod, model_catalog as model_catalog_mod
from jiuwenswarm.common import multimodal_store as multimodal_store_mod
from jiuwenswarm.common.multimodal_models import MultimodalError
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2 import assembly, bootstrap
from jiuwenswarm.extensions_v2.handler_ops.model import _sanitize_api_base
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.webui.call_context import (
    WebUIConnectionContext,
    current_auth_session,
    current_connection,
)
from jiuwenswarm.extensions_v2.webui.contributions import UiCatalog, UiContribution, WebUICatalogService
from jiuwenswarm.extensions_v2.webui.models import RenderTarget, UiActionInput, UiActionOutput
from jiuwenswarm.extensions_v2.webui.registry import ActiveRenderRegistry
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime


class _FakeTransport:
    async def send_render(self, frame: Any) -> bool:
        del frame
        return True

    async def send_clear(self, frame: Any) -> bool:
        del frame
        return True

    async def notify_packages_changed(self, connection_id: str, session_id: str, package_ids: list[str]) -> bool:
        del connection_id, session_id, package_ids
        return True

    async def notify_publication_changed(self, connection_id: str) -> None:
        del connection_id


def _ready_bus_and_runtime(
    *,
    catalog: WebUICatalogService | None = None,
) -> tuple[ExtensionEventBus, WebUIRuntime]:
    bus = ExtensionEventBus()
    runtime = WebUIRuntime(
        bus=bus,
        transport=_FakeTransport(),
        registry=ActiveRenderRegistry(),
        catalog=catalog,
    )
    bootstrap.register_event_types(bus, runtime)
    bootstrap.register_handlers(bus, runtime, request_invocation_guard=lambda ops: False)
    return bus, runtime


def _sample_config() -> dict[str, Any]:
    return {
        "models": {
            "defaults": [
                {
                    "model_id": "m-default",
                    "alias": "Main GPT",
                    "is_default": True,
                    "unknown_root": "should-not-leak",
                    "model_client_config": {
                        "model_name": "gpt-4.1",
                        "client_provider": "OpenAI",
                        "api_base": "https://user:secret@example.test/v1?token=secret#frag",
                        "api_key": "sk-default-secret",
                        "custom_headers": {"Authorization": "Bearer header-secret"},
                        "supports_vision": "true",
                        "vendor_key": "openai",
                        "plan": "pro",
                        "endpoint_profile": "default",
                        "unknown_mcc": "exec:secret-cmd",
                    },
                    "model_config_obj": {
                        "context_window": 128000,
                        "max_tokens": 4096,
                        "temperature": 0.2,
                        "reasoning_level": True,
                    },
                },
                {
                    "model_id": "m-agentos",
                    "alias": "AgentOS Backup",
                    "model_client_config": {
                        "model_name": "backup-llm",
                        "client_provider": "OpenAI",
                        "api_base": "https://agentos.example.test/v1",
                        "api_key": "exec:vault-secret",
                    },
                    "model_config_obj": {
                        "_source": "agentos",
                        "reasoning_level": False,
                    },
                },
            ],
        },
        "model_groups": [
            {
                "model_group_id": "grp-1",
                "display_name": "Fast Group",
                "enabled": True,
                "is_default": True,
                "routes": [{"model_id": "m-default", "weight": 1}],
                "request_config": {"temperature": 0.5},
                "routing": {"timeout_seconds": 30, "internal_secret": "drop-me"},
            },
        ],
    }


def _login_entry(_session_id: str) -> dict[str, Any]:
    return {
        "model_id": "login-model",
        "alias": "Free Login",
        "is_free": True,
        "source": LOGIN_MODEL_SOURCE,
        "model_client_config": {
            "model_name": "free-model-login",
            "client_provider": "OpenAI",
            "api_base": "https://login.example.test/v1?access_token=login-tok",
            "api_key": "should-report-false-for-login",
        },
        "model_config_obj": {
            "reasoning_level": "medium",
        },
    }


def _sample_multimodal_snapshot() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "models": [
            {
                "model_id": "mm_11111111-1111-4111-8111-111111111111",
                "display_name": "Vision Pro",
                "purpose": "analysis",
                "capabilities": ["vision"],
                "references": ["vision"],
                "provider": "openai",
                "protocol": "openai",
                "api_base": "https://mm-user:mm-pass@mm.example.test/v1?key=mm-secret#h",
                "model_name": "gpt-vision",
                "api_key_configured": True,
                "api_key": "sk-mm-secret",
            },
        ],
        "tools": {
            "vision": {"model_id": "mm_11111111-1111-4111-8111-111111111111", "enabled": True},
            "audio": {"model_id": None, "enabled": False},
            "video": {"model_id": None, "enabled": False},
            "visual_gen": {"model_id": None, "enabled": False},
            "video_gen": {"model_id": None, "enabled": False},
        },
    }


def _patch_full_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _sample_config()
    monkeypatch.setattr(config_mod, "get_config", lambda: cfg)

    def fake_available(config: dict[str, Any] | None = None, session_id: str | None = None):
        del config
        entries = list(cfg["models"]["defaults"])
        if session_id:
            entries.append(_login_entry(session_id))
        return entries

    monkeypatch.setattr(config_mod, "get_available_models", fake_available)
    monkeypatch.setattr(
        model_catalog_mod.ModelCatalog,
        "list_public_groups",
        lambda self: [
            {
                "model_group_id": "grp-1",
                "display_name": "Fast Group",
                "enabled": True,
                "is_default": True,
                "routes": [{"model_id": "m-default", "weight": 1}],
                "request_config": {"temperature": 0.5},
                "routing": {"timeout_seconds": 30},
            },
        ],
    )
    monkeypatch.setattr(
        browser_config,
        "browser_decision_state",
        lambda config: {
            "decision_mode": "hybrid",
            "decision_provider": "custom",
            "decision_model": "jev-1",
            "decision_display_name": "Jev One",
            "decision_api_base": "https://jev:jev-pass@jev.example.test/v1?api_key=jev-secret#f",
            "jev_key_configured": True,
            "api_key_env": "JEV_SECRET_ENV",
            "api_key": "jev-raw-secret",
        },
    )
    monkeypatch.setattr(
        multimodal_store_mod.MultimodalStore,
        "read",
        lambda self: _sample_multimodal_snapshot(),
    )


async def _build_ops(bus: ExtensionEventBus, *, session_context=None):
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    assert builder is not None
    return builder.build(session_context=session_context)


@pytest.mark.asyncio
async def test_model_list_returns_all_four_categories_sanitized_without_session_context(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_full_sources(monkeypatch)
    bus, runtime = _ready_bus_and_runtime()
    captured: dict[str, Any] = {}

    async def handler(event: Event, ops, next_handler):
        del event, next_handler
        assert ops.session_context is None
        captured["snapshot"] = await ops.model.list()
        return UiActionOutput(accepted=True, status="ok")

    bus.register_event_handler("ui.ready", handler, {}, HandlerLevel.USER)
    await _build_ops(bus)
    await runtime.dispatch(
        UiActionInput(
            event_type="ui.ready",
            target=RenderTarget(
                session_id="",
                slot_id="application.sidebar.footer",
                package_id="pkg.a",
                scope="application",
            ),
            payload={},
        ),
        user_id="u1",
        channel_id="web",
        connection_id="ws-1",
        auth_session="sess-alpha",
    )

    snap = captured["snapshot"]
    assert set(snap) == {
        "models",
        "model_groups",
        "decision_models",
        "multimodal_models",
        "multimodal_tools",
    }
    assert [m["source"] for m in snap["models"]] == ["defaults", "agentos", "login"]
    default_m, agentos_m, login_m = snap["models"]
    assert default_m["api_base"] == "https://example.test/v1"
    assert default_m["has_api_key"] is True
    assert default_m["read_only"] is False
    assert default_m["context_window_tokens"] == 128000
    assert default_m["max_tokens"] == 4096
    assert default_m["temperature"] == 0.2
    assert default_m["reasoning_level"] == "on"
    assert default_m["supports_vision"] is True
    assert default_m["vendor_key"] == "openai"
    assert default_m["plan"] == "pro"
    assert default_m["endpoint_profile"] == "default"
    assert agentos_m["is_agentos"] is True
    assert agentos_m["read_only"] is True
    assert agentos_m["reasoning_level"] == "off"
    assert login_m["is_free"] is True
    assert login_m["read_only"] is True
    assert login_m["has_api_key"] is False
    assert login_m["api_base"] == "https://login.example.test/v1"

    assert len(snap["model_groups"]) == 1
    assert snap["model_groups"][0]["model_group_id"] == "grp-1"

    assert len(snap["decision_models"]) == 1
    assert snap["decision_models"][0] == {
        "decision_mode": "hybrid",
        "decision_provider": "custom",
        "decision_model": "jev-1",
        "decision_display_name": "Jev One",
        "decision_api_base": "https://jev.example.test/v1",
        "jev_key_configured": True,
    }

    assert len(snap["multimodal_models"]) == 1
    assert snap["multimodal_models"][0]["api_base"] == "https://mm.example.test/v1"
    assert snap["multimodal_models"][0]["api_key_configured"] is True
    assert snap["multimodal_tools"]["vision"]["enabled"] is True

    serialized = json.dumps(snap)
    for forbidden in (
        "sk-default-secret",
        "header-secret",
        "custom_headers",
        "exec:",
        "vault-secret",
        "jev-raw-secret",
        "JEV_SECRET_ENV",
        "sk-mm-secret",
        "sess-alpha",
        "login-tok",
        "should-not-leak",
        "unknown_root",
        "unknown_mcc",
        '"api_key"',
    ):
        assert forbidden not in serialized


def test_sanitize_api_base_strips_credentials_and_fails_closed():
    assert (
        _sanitize_api_base("https://user:secret@example.test/v1?token=secret#frag")
        == "https://example.test/v1"
    )
    assert _sanitize_api_base("https://[::1]:8443/v1?k=v") == "https://[::1]:8443/v1"
    assert _sanitize_api_base("https://api.example.com/v1") == "https://api.example.com/v1"
    assert _sanitize_api_base("https://example.test:notaport/v1") == ""
    assert _sanitize_api_base("/relative/path") == ""
    assert _sanitize_api_base("") == ""
    assert _sanitize_api_base(None) == ""
    assert _sanitize_api_base(123) == ""


@pytest.mark.asyncio
async def test_adapter_consumes_auth_session_without_leaking_it(monkeypatch: pytest.MonkeyPatch):
    catalog = UiCatalog(items=(
        UiContribution("pkg.a", "web.slot.contribution", "panel", "conversation.panel.right", order=1),
    ))
    catalog_service = WebUICatalogService(lambda: ())
    monkeypatch.setattr(catalog_service, "current", lambda: catalog)
    bus, runtime = _ready_bus_and_runtime(catalog=catalog_service)
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)

    seen: dict[str, Any] = {}

    async def handler(event: Event, ops, next_handler):
        del next_handler
        action = event.event_input
        seen["payload"] = dict(action.payload)
        seen["session_meta"] = dict(ops.session_context.metadata) if ops.session_context else {}
        seen["auth_session"] = current_auth_session()
        seen["conn_repr"] = repr(current_connection())
        return UiActionOutput(accepted=True, status="ok")

    bus.register_event_handler("ui.ready", handler, {}, HandlerLevel.USER)
    await _build_ops(bus)
    adapter = WebUIDispatchAdapter()
    request = AgentRequest(
        request_id="req-1",
        channel_id="web",
        user_id="user-1",
        session_id="sess-1",
        req_method=ReqMethod.WEBUI_DISPATCH,
        params={
            "event": "ui.ready",
            "session_id": "sess-1",
            "target": {"slot_id": "conversation.panel.right", "package_id": "pkg.a"},
            "payload": {},
            E2A_AUTH_SESSION_PARAM_KEY: "  secret-ws-auth  ",
        },
        metadata={"ws_id": "ws-leak-check"},
    )
    response = await adapter.handle(request)

    assert response.ok is True
    assert seen["auth_session"] == "secret-ws-auth"
    assert seen["payload"] == {}
    assert "secret-ws-auth" not in json.dumps(seen["session_meta"])
    assert E2A_AUTH_SESSION_PARAM_KEY not in seen["session_meta"]
    assert "secret-ws-auth" not in json.dumps(response.metadata or {})
    assert E2A_AUTH_SESSION_PARAM_KEY not in json.dumps(response.metadata or {})
    assert "secret-ws-auth" not in seen["conn_repr"]
    assert "secret-ws-auth" not in repr(WebUIConnectionContext("ws-x", auth_session="secret-ws-auth"))


@pytest.mark.asyncio
async def test_adapter_list_ready_fanout_forwards_auth_session_to_each_package(
    monkeypatch: pytest.MonkeyPatch,
):
    slot = "conversation.input.above"
    catalog = UiCatalog(items=(
        UiContribution("pkg.a", "web.slot.contribution", "one", slot, order=1),
        UiContribution("pkg.b", "web.slot.contribution", "two", slot, order=2),
    ))
    seen: list[tuple[str, dict[str, Any]]] = []

    async def dispatch(action, **kwargs):
        seen.append((action.target.package_id, dict(kwargs)))
        return UiActionOutput(True, "rendered")

    runtime = SimpleNamespace(
        catalog=lambda: SimpleNamespace(current=lambda: catalog),
        dispatch=AsyncMock(side_effect=dispatch),
        remember_ready_client=Mock(),
    )
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)

    response = await WebUIDispatchAdapter().handle(AgentRequest(
        request_id="req-fanout",
        channel_id="web",
        user_id="user-1",
        session_id="s1",
        req_method=ReqMethod.WEBUI_DISPATCH,
        metadata={"ws_id": "ws-fanout"},
        params={
            "event": "ui.ready",
            "target": {"slot_id": slot, "instance_key": "turn-1"},
            E2A_AUTH_SESSION_PARAM_KEY: "  fanout-sess  ",
        },
    ))

    assert response.ok is True
    assert response.payload["accepted"] is True
    assert seen == [
        ("pkg.a", {"user_id": "user-1", "channel_id": "web", "connection_id": "ws-fanout", "auth_session": "fanout-sess"}),
        ("pkg.b", {"user_id": "user-1", "channel_id": "web", "connection_id": "ws-fanout", "auth_session": "fanout-sess"}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_value", [12345, None, "   "])
async def test_adapter_normalizes_invalid_or_blank_auth_session_and_clears_previous(
    monkeypatch: pytest.MonkeyPatch,
    raw_value: Any,
):
    catalog = UiCatalog(items=(
        UiContribution("pkg.a", "web.slot.contribution", "panel", "conversation.panel.right", order=1),
    ))
    catalog_service = WebUICatalogService(lambda: ())
    monkeypatch.setattr(catalog_service, "current", lambda: catalog)
    bus, runtime = _ready_bus_and_runtime(catalog=catalog_service)
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)

    observed: list[str] = []

    async def handler(event: Event, ops, next_handler):
        del event, ops, next_handler
        observed.append(current_auth_session())
        return UiActionOutput(accepted=True, status="ok")

    bus.register_event_handler("ui.ready", handler, {}, HandlerLevel.USER)
    await _build_ops(bus)
    adapter = WebUIDispatchAdapter()
    # Keep connection alive across both requests to verify blank/invalid input overwrites the old session.
    with runtime._connection_scope("ws-norm", user_id="user-1", auth_session="old-sess"):
        assert current_auth_session() == "old-sess"
        response = await adapter.handle(AgentRequest(
            request_id="req-norm",
            channel_id="web",
            user_id="user-1",
            session_id="s1",
            req_method=ReqMethod.WEBUI_DISPATCH,
            metadata={"ws_id": "ws-norm"},
            params={
                "event": "ui.ready",
                "session_id": "s1",
                "target": {"slot_id": "conversation.panel.right", "package_id": "pkg.a"},
                E2A_AUTH_SESSION_PARAM_KEY: raw_value,
            },
        ))

    assert response.ok is True
    assert observed == [""]


@pytest.mark.asyncio
async def test_connection_scope_reentry_gc_and_disconnect_lifecycle():
    _, runtime = _ready_bus_and_runtime()

    # 1. Reentrant _connection_scope(auth_session=None) preserves the active auth_session.
    observed: list[str] = []
    with runtime._connection_scope("ws-life", user_id="u1", auth_session="sess-live"):
        observed.append(current_auth_session())
        with runtime._connection_scope("ws-life", user_id="u1"):
            observed.append(current_auth_session())
    assert observed == ["sess-live", "sess-live"]

    # 2. WeakValueDictionary GC drops auth_session cleanly on subsequent scope creation.
    gc.collect()
    with runtime._connection_scope("ws-life", user_id="u1"):
        assert current_auth_session() == ""

    # 3. drop_connection() clears auth_session, marks closed, and blocks late writes.
    holder: dict[str, WebUIConnectionContext] = {}
    with runtime._connection_scope("ws-drop", user_id="u1", auth_session="sess-drop"):
        conn = current_connection()
        assert conn is not None
        holder["conn"] = conn
        await runtime.drop_connection("ws-drop")
        assert conn.closed is True
        assert conn.auth_session == ""
        assert current_auth_session() == ""

    with runtime._connection_scope("ws-drop", user_id="u1", auth_session="late-sess"):
        assert holder["conn"].auth_session == ""
        assert current_auth_session() == ""

    # 4. shutdown() clears auth_session on active connections.
    with runtime._connection_scope("ws-shut", user_id="u1", auth_session="sess-shut"):
        conn_shut = current_connection()
        assert conn_shut is not None
        await runtime.shutdown()
        assert conn_shut.closed is True
        assert conn_shut.auth_session == ""


@pytest.mark.asyncio
async def test_concurrent_dispatches_isolate_auth_sessions(monkeypatch: pytest.MonkeyPatch):
    _patch_full_sources(monkeypatch)
    original_available = config_mod.get_available_models

    def differentiated_available(config: dict[str, Any] | None = None, session_id: str | None = None):
        entries = original_available(config, session_id)
        if session_id:
            visible_model_name = {"acct-a": "free-model-A", "acct-b": "free-model-B"}.get(
                session_id,
                "free-model-login",
            )
            for entry in entries:
                if entry.get("source") == LOGIN_MODEL_SOURCE:
                    entry["model_client_config"]["model_name"] = visible_model_name
        return entries

    monkeypatch.setattr(config_mod, "get_available_models", differentiated_available)
    bus, runtime = _ready_bus_and_runtime()
    results: dict[str, list[str]] = {}
    barrier = asyncio.Event()
    entered = 0

    async def handler(event: Event, ops, next_handler):
        nonlocal entered
        del next_handler
        ws_key = event.event_input.target.package_id
        entered += 1
        if entered == 2:
            barrier.set()
        await barrier.wait()
        snap = await ops.model.list()
        results[ws_key] = [m["model_name"] for m in snap["models"] if m["source"] == "login"]
        return UiActionOutput(accepted=True, status="ok")

    bus.register_event_handler("ui.ready", handler, {}, HandlerLevel.USER)
    await _build_ops(bus)
    await asyncio.gather(
        runtime.dispatch(
            UiActionInput(
                event_type="ui.ready",
                target=RenderTarget(
                    session_id="",
                    slot_id="application.sidebar.footer",
                    package_id="pkg.a",
                    scope="application",
                ),
                payload={},
            ),
            connection_id="ws-a",
            auth_session="acct-a",
        ),
        runtime.dispatch(
            UiActionInput(
                event_type="ui.ready",
                target=RenderTarget(
                    session_id="",
                    slot_id="application.sidebar.footer",
                    package_id="pkg.b",
                    scope="application",
                ),
                payload={},
            ),
            connection_id="ws-b",
            auth_session="acct-b",
        ),
    )
    assert results == {"pkg.a": ["free-model-A"], "pkg.b": ["free-model-B"]}


@pytest.mark.asyncio
async def test_unconfigured_decision_and_multimodal_return_empty_without_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    _patch_full_sources(monkeypatch)
    monkeypatch.setattr(
        browser_config,
        "browser_decision_state",
        lambda config: {"decision_mode": "llm", "jev_key_configured": False},
    )

    def raise_not_configured(self):
        del self
        raise MultimodalError("MM_NOT_CONFIGURED")

    monkeypatch.setattr(multimodal_store_mod.MultimodalStore, "read", raise_not_configured)
    bus, _ = _ready_bus_and_runtime()
    ops = await _build_ops(bus)
    with caplog.at_level(logging.WARNING):
        snap = await ops.model.list()

    assert snap["decision_models"] == []
    assert snap["multimodal_models"] == []
    assert snap["multimodal_tools"] == {}
    assert [m["source"] for m in snap["models"]] == ["defaults", "agentos"]
    assert not any(rec.levelno >= logging.WARNING and "ModelOps" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_best_effort_degradation_isolates_failures(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    _patch_full_sources(monkeypatch)

    def raise_read_failed(self):
        del self
        raise MultimodalError("MM_CONFIG_READ_FAILED")

    monkeypatch.setattr(multimodal_store_mod.MultimodalStore, "read", raise_read_failed)
    monkeypatch.setattr(
        model_catalog_mod.ModelCatalog,
        "list_public_groups",
        lambda self: (_ for _ in ()).throw(RuntimeError("groups boom")),
    )
    monkeypatch.setattr(
        browser_config,
        "browser_decision_state",
        lambda config: (_ for _ in ()).throw(RuntimeError("jev boom")),
    )
    bus, _ = _ready_bus_and_runtime()
    ops = await _build_ops(bus)
    with caplog.at_level(logging.WARNING):
        snap = await ops.model.list()

    assert len(snap["models"]) == 2
    assert snap["model_groups"] == []
    assert snap["decision_models"] == []
    assert snap["multimodal_models"] == []
    assert snap["multimodal_tools"] == {}
    warnings = [r.message for r in caplog.records if r.levelno >= logging.WARNING and "ModelOps" in r.message]
    assert len(warnings) == 3

    # get_config() failure empties config-backed categories but keeps multimodal working.
    caplog.clear()
    monkeypatch.setattr(
        config_mod,
        "get_config",
        lambda: (_ for _ in ()).throw(RuntimeError("config boom")),
    )
    monkeypatch.setattr(
        multimodal_store_mod.MultimodalStore,
        "read",
        lambda self: _sample_multimodal_snapshot(),
    )
    with caplog.at_level(logging.WARNING):
        snap2 = await ops.model.list()

    assert snap2["models"] == []
    assert snap2["model_groups"] == []
    assert snap2["decision_models"] == []
    assert len(snap2["multimodal_models"]) == 1
    assert any("config read failed" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_returned_snapshot_is_isolated_from_caller_mutation(monkeypatch: pytest.MonkeyPatch):
    _patch_full_sources(monkeypatch)
    bus, _ = _ready_bus_and_runtime()
    ops = await _build_ops(bus)

    first = await ops.model.list()
    first["models"][0]["model_name"] = "mutated"
    first["models"].clear()
    first["model_groups"][0]["routes"].clear()
    first["multimodal_tools"]["vision"]["enabled"] = False

    second = await ops.model.list()
    assert second["models"][0]["model_name"] == "gpt-4.1"
    assert len(second["model_groups"][0]["routes"]) == 1
    assert second["multimodal_tools"]["vision"]["enabled"] is True


@pytest.mark.asyncio
async def test_without_auth_session_returns_only_configured_models(monkeypatch: pytest.MonkeyPatch):
    _patch_full_sources(monkeypatch)
    bus, _ = _ready_bus_and_runtime()
    ops = await _build_ops(bus)
    snap = await ops.model.list()
    assert [m["source"] for m in snap["models"]] == ["defaults", "agentos"]
