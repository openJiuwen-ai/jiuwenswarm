# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read-only ``ops.model`` namespace contributed during ``ops.build``.

Exposes a sanitized snapshot of configured models (defaults, agentos backup
models, and login-provided free models for the trusted WS auth session),
model groups, the Jev decision model, and multimodal models/tools.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any
from urllib.parse import urlsplit

from openjiuwen.core.events import (
    OPS_BUILD_EVENT_TYPE,
    Event,
    EventHandlerOps,
    EventHandlerOpsBuilder,
    EventNext,
    ExtensionEventBus,
    HandlerLevel,
)

from jiuwenswarm.extensions_v2.webui.call_context import current_auth_session

logger = logging.getLogger(__name__)


def _sanitize_api_base(value: Any) -> str:
    """Return ``scheme://host[:port]/path`` or ``""`` on invalid input.

    Strips ``username``, ``password``, ``query``, and ``fragment`` so URL
    credentials never leak through ``ops.model.list()``.
    """
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        return ""
    host = parsed.hostname
    if not parsed.scheme or not host:
        return ""
    bracketed_host = f"[{host}]" if ":" in host else host
    netloc = f"{bracketed_host}:{port}" if port is not None else bracketed_host
    return f"{parsed.scheme}://{netloc}{parsed.path}"


def _project_model_entry(entry: dict[str, Any]) -> dict[str, Any]:
    from agent_gateway.auth.model_catalog import is_login_model

    from jiuwenswarm.common.config_panel.models_handlers import reasoning_level_display
    from jiuwenswarm.common.context_window import DEFAULT_CONTEXT_WINDOW_TOKENS, parse_positive_int
    from jiuwenswarm.common.model_config_validation import parse_model_bool

    mcc = entry.get("model_client_config")
    mcc = mcc if isinstance(mcc, dict) else {}
    mco = entry.get("model_config_obj")
    mco = mco if isinstance(mco, dict) else {}

    model_name = str(mcc.get("model_name") or "").strip()
    if is_login_model(entry):
        source = "login"
    elif mco.get("_source") == "agentos":
        source = "agentos"
    else:
        source = "defaults"

    projected: dict[str, Any] = {
        "model_id": str(entry.get("model_id") or ""),
        "model_name": model_name,
        "alias": str(entry.get("alias") or ""),
        "provider": str(mcc.get("client_provider") or ""),
        "api_base": _sanitize_api_base(mcc.get("api_base")),
        "source": source,
        "is_default": bool(entry.get("is_default")),
        "is_agentos": source == "agentos",
        "is_free": bool(entry.get("is_free")),
        "read_only": source in ("agentos", "login"),
        "enabled": bool(model_name),
        "has_api_key": False if source == "login" else bool(mcc.get("api_key")),
        "reasoning_level": reasoning_level_display(mco.get("reasoning_level")),
        "vendor_key": str(mcc.get("vendor_key") or entry.get("vendor_key") or ""),
        "plan": str(mcc.get("plan") or entry.get("plan") or ""),
        "endpoint_profile": str(mcc.get("endpoint_profile") or ""),
    }
    if model_name:
        projected["context_window_tokens"] = (
            parse_positive_int(mco.get("context_window")) or DEFAULT_CONTEXT_WINDOW_TOKENS
        )
    max_tokens = parse_positive_int(mco.get("max_tokens"))
    if max_tokens is not None:
        projected["max_tokens"] = max_tokens
    temperature = mco.get("temperature")
    if temperature is not None:
        projected["temperature"] = copy.deepcopy(temperature)
    if "supports_vision" in mcc:
        projected["supports_vision"] = parse_model_bool(mcc.get("supports_vision"))
    return projected


def _read_models_sync(config: dict[str, Any], auth_session: str) -> list[dict[str, Any]]:
    from jiuwenswarm.common.config import get_available_models

    entries = get_available_models(config, auth_session or None)
    if not isinstance(entries, list):
        return []
    return [_project_model_entry(entry) for entry in entries if isinstance(entry, dict)]


def _read_model_groups_sync(config: dict[str, Any]) -> list[dict[str, Any]]:
    from jiuwenswarm.common.model_catalog import ModelCatalog

    groups = ModelCatalog(config).list_public_groups()
    return copy.deepcopy(groups) if isinstance(groups, list) else []


def _read_decision_models_sync(config: dict[str, Any]) -> list[dict[str, Any]]:
    from jiuwenswarm.common.browser_config import browser_decision_state

    state = browser_decision_state(config)
    if not isinstance(state, dict) or state.get("jev_key_configured") is not True:
        return []
    return [
        {
            "decision_mode": state.get("decision_mode", "llm"),
            "decision_provider": state.get("decision_provider", ""),
            "decision_model": state.get("decision_model", ""),
            "decision_display_name": state.get("decision_display_name", ""),
            "decision_api_base": _sanitize_api_base(state.get("decision_api_base")),
            "jev_key_configured": True,
        },
    ]


def _read_multimodal_sync() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    from jiuwenswarm.common.multimodal_models import MultimodalError
    from jiuwenswarm.common.multimodal_store import MultimodalStore

    try:
        snapshot = MultimodalStore().read()
    except MultimodalError as exc:
        if exc.code == "MM_NOT_CONFIGURED":
            return [], {}
        logger.warning("[ModelOps] multimodal read failed: code=%s", exc.code)
        return [], {}
    except Exception as exc:  # noqa: BLE001 - best-effort isolation
        logger.warning("[ModelOps] multimodal read failed: %s", type(exc).__name__)
        return [], {}

    raw_models = snapshot.get("models") if isinstance(snapshot, dict) else None
    models: list[dict[str, Any]] = []
    if isinstance(raw_models, list):
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            models.append(
                {
                    "model_id": item.get("model_id", ""),
                    "display_name": item.get("display_name", ""),
                    "purpose": item.get("purpose", ""),
                    "capabilities": copy.deepcopy(item.get("capabilities", [])),
                    "references": copy.deepcopy(item.get("references", [])),
                    "provider": item.get("provider", ""),
                    "protocol": item.get("protocol", ""),
                    "api_base": _sanitize_api_base(item.get("api_base")),
                    "model_name": item.get("model_name", ""),
                    "api_key_configured": bool(item.get("api_key_configured")),
                },
            )

    raw_tools = snapshot.get("tools") if isinstance(snapshot, dict) else None
    tools: dict[str, dict[str, Any]] = {}
    if isinstance(raw_tools, dict):
        for slot, binding in raw_tools.items():
            if not isinstance(slot, str) or not isinstance(binding, dict):
                continue
            tools[slot] = {
                "model_id": binding.get("model_id"),
                "enabled": bool(binding.get("enabled")),
            }
    return models, tools


def _read_model_snapshot_sync(auth_session: str) -> dict[str, Any]:
    from jiuwenswarm.common.config import get_config

    models: list[dict[str, Any]] = []
    model_groups: list[dict[str, Any]] = []
    decision_models: list[dict[str, Any]] = []

    config: dict[str, Any] | None = None
    try:
        config = get_config()
    except Exception as exc:  # noqa: BLE001 - best-effort isolation
        logger.warning("[ModelOps] config read failed: %s", type(exc).__name__)

    if isinstance(config, dict):
        try:
            models = _read_models_sync(config, auth_session)
        except Exception as exc:  # noqa: BLE001 - best-effort isolation
            logger.warning("[ModelOps] models read failed: %s", type(exc).__name__)

        try:
            model_groups = _read_model_groups_sync(config)
        except Exception as exc:  # noqa: BLE001 - best-effort isolation
            logger.warning("[ModelOps] model_groups read failed: %s", type(exc).__name__)

        try:
            decision_models = _read_decision_models_sync(config)
        except Exception as exc:  # noqa: BLE001 - best-effort isolation
            logger.warning("[ModelOps] decision_models read failed: %s", type(exc).__name__)

    multimodal_models, multimodal_tools = _read_multimodal_sync()
    return {
        "models": models,
        "model_groups": model_groups,
        "decision_models": decision_models,
        "multimodal_models": multimodal_models,
        "multimodal_tools": multimodal_tools,
    }


async def model_list(ops: EventHandlerOps) -> dict[str, Any]:
    """Return a sanitized snapshot of all four configured model categories."""
    del ops
    # Read ContextVar on the event-loop task before hopping to a worker thread.
    auth_session = current_auth_session()
    return await asyncio.to_thread(_read_model_snapshot_sync, auth_session)


async def model_select(ops: EventHandlerOps, model_id: str, reason: str) -> dict[str, str]:
    """Stage a candidate for this handler only. Never mutate session selection."""
    from jiuwenswarm.extensions_v2.event_types.model_before_bind import current_transaction

    tx = current_transaction()
    if tx is None:
        return {"status": "rejected", "reason": "inactive"}
    return tx.stage(ops, model_id, reason)


def register_model_ops(bus: ExtensionEventBus) -> None:
    """Contribute the ``ops.model`` namespace during ``ops.build``."""

    async def build(
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> EventHandlerOpsBuilder:
        del ops
        builder = await next_handler(event)
        if not isinstance(builder, EventHandlerOpsBuilder):
            raise TypeError("ops.build must return EventHandlerOpsBuilder")
        builder.add_namespace("model")
        builder.add_method("model", "list", model_list)
        builder.add_method("model", "select", model_select)
        return builder

    bus.register_event_handler(
        OPS_BUILD_EVENT_TYPE,
        build,
        {},
        HandlerLevel.BUILTIN,
    )
