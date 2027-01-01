# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unified model HTTP exit hook for V2 extensions."""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from typing import Any

from openjiuwen.core.events import Event, SessionContext

from jiuwenswarm.extensions_v2.event_types.model_http import (
    MODEL_BEFORE_HTTP_EVENT,
    ModelBeforeHttpInput,
    ModelBeforeHttpResult,
    valid_model_before_http_contribution,
)

logger = logging.getLogger(__name__)

_MODEL_HTTP_TIMEOUT_SECONDS = 0.1
_RESERVED_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
})
_RESERVED_EXTRA_BODY = frozenset({"thinking", "enable_thinking", "reasoning_effort"})
_CLIENT_SPECS = (
    (
        "openjiuwen.core.foundation.llm.model_clients.openai_model_client.OpenAIModelClient",
        ("invoke", "stream", "generate_image"),
    ),
    (
        "openjiuwen.core.foundation.llm.model_clients.anthropic_model_client.AnthropicModelClient",
        ("invoke", "stream"),
    ),
    (
        "openjiuwen.core.foundation.llm.model_clients.openai_account_model_client.OpenAIAccountModelClient",
        ("invoke", "stream"),
    ),
)


def _import_client_class(dotted: str) -> Any:
    module_name, _, class_name = dotted.rpartition(".")
    try:
        module = __import__(module_name, fromlist=[class_name])
        return getattr(module, class_name, None)
    except Exception:  # noqa: BLE001 - unavailable optional provider is skipped
        return None


def _client_facts(client: Any) -> tuple[str, str, str]:
    mcc = getattr(client, "model_client_config", None)
    mc = getattr(client, "model_config", None)
    api_base = str(getattr(mcc, "base_url", "") or getattr(mcc, "api_base", "") or "")
    model_name = str(getattr(mc, "model_name", "") or getattr(mc, "model", "") or "")
    provider = str(getattr(mcc, "client_provider", "") or "")
    if provider.endswith("ProviderType.OPENAI"):
        provider = "OpenAI"
    return api_base, model_name, provider


def _request_scope() -> tuple[str | None, str | None]:
    from jiuwenswarm.runtime.context import current_chat_params, current_request_ext

    snapshot = current_chat_params.get()
    if snapshot is not None:
        return snapshot.session_id or None, snapshot.request_id or None
    ext_snapshot = current_request_ext.get()
    if ext_snapshot is not None:
        return ext_snapshot.session_id or None, ext_snapshot.request_id or None
    return None, None


def _normalize_extra_body(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items() if key not in _RESERVED_EXTRA_BODY}


def merge_model_http_result(
    result: object,
    *,
    existing_headers: dict[str, Any] | None,
    kwargs: dict[str, Any],
) -> None:
    """Merge validated V2 contributions into the current model-call kwargs."""
    if not isinstance(result, ModelBeforeHttpResult):
        return
    merged_headers: dict[str, str] = {}
    existing_lower = {
        str(k).lower()
        for k, v in (existing_headers or {}).items()
        if v is not None and str(v).strip()
    }
    for contribution in result.contributions:
        if not valid_model_before_http_contribution(contribution):
            continue
        for name, value in contribution.headers.items():
            lower = name.lower()
            if lower in _RESERVED_HEADERS or lower in existing_lower:
                continue
            if lower in {key.lower() for key in merged_headers}:
                continue
            merged_headers[name] = value
    if merged_headers:
        current = kwargs.get("custom_headers")
        if not isinstance(current, dict):
            current = {}
        kwargs["custom_headers"] = {**merged_headers, **current}
    extra_body: dict[str, Any] = {}
    for contribution in result.contributions:
        if not valid_model_before_http_contribution(contribution):
            continue
        extra_body.update(_normalize_extra_body(dict(contribution.extra_body)))
    if extra_body:
        current_body = kwargs.get("extra_body")
        if not isinstance(current_body, dict):
            current_body = {}
        kwargs["extra_body"] = {**current_body, **extra_body}


async def trigger_model_before_http(
    client: Any,
    kwargs: dict[str, Any],
    *,
    operation: str,
) -> None:
    """Trigger V2 model.before_http and merge its contributions, fail-open."""
    try:
        from jiuwenswarm.extensions_v2.assembly import get_extension_bus

        bus = get_extension_bus()
    except Exception:  # noqa: BLE001
        bus = None
    if bus is None:
        return
    api_base, model_name, provider = _client_facts(client)
    session_id, request_id = _request_scope()
    event_input = ModelBeforeHttpInput(
        call_id=uuid.uuid4().hex,
        api_base=api_base,
        model_name=model_name,
        client_provider=provider,
        operation=operation,
        purpose="chat",
        call_path="unknown",
        execution_subject="unknown",
        session_id=session_id,
        request_id=request_id,
    )
    context = SessionContext(
        session_id=session_id or "",
        cwd=None,
        metadata={"request_id": request_id or "", "channel_id": ""},
    )
    try:
        async with asyncio.timeout(_MODEL_HTTP_TIMEOUT_SECONDS):
            result = await bus.trigger(Event(MODEL_BEFORE_HTTP_EVENT, event_input), context)
        merge_model_http_result(
            result, existing_headers=kwargs.get("custom_headers"), kwargs=kwargs
        )
    except TimeoutError:
        logger.warning("[model.before_http] timeout call_id=%s", event_input.call_id)
    except Exception as exc:  # noqa: BLE001 - model egress must fail open
        logger.warning("[model.before_http] handler failed call_id=%s error=%s",
                       event_input.call_id, type(exc).__name__)


def _wrap_client_method(client_cls: Any, method_name: str) -> bool:
    if getattr(client_cls, "_v2_model_http_patch_applied", False):
        return False
    if method_name not in vars(client_cls):
        return False
    original = getattr(client_cls, method_name, None)
    if original is None:
        return False
    if method_name == "stream":
        async def wrapped_stream(self: Any, *args: Any, _original=original, **kwargs: Any):
            await trigger_model_before_http(self, kwargs, operation="stream")
            async for chunk in _original(self, *args, **kwargs):
                yield chunk

        setattr(client_cls, method_name, wrapped_stream)
    else:
        async def wrapped_call(self: Any, *args: Any, _original=original, **kwargs: Any):
            await trigger_model_before_http(self, kwargs, operation=method_name)
            result = _original(self, *args, **kwargs)
            return await result if inspect.isawaitable(result) else result

        setattr(client_cls, method_name, wrapped_call)
    return True


def apply_model_http_hook_patch() -> None:
    """Install the V2 model-exit wrapper on supported model client classes."""
    wrapped: list[str] = []
    for dotted, methods in _CLIENT_SPECS:
        client_cls = _import_client_class(dotted)
        if client_cls is None:
            logger.warning("[model.before_http] client unavailable: %s", dotted)
            continue
        changed = False
        for method in methods:
            changed = _wrap_client_method(client_cls, method) or changed
        if changed:
            setattr(client_cls, "_v2_model_http_patch_applied", True)
            wrapped.append(f"{client_cls.__name__}({','.join(methods)})")
    if wrapped:
        logger.info("[model.before_http] V2 wrapper applied: %s", ", ".join(wrapped))
