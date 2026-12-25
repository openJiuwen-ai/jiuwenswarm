# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Model-group ordered failover for single-agent sessions without MoA."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from typing import Any, Callable

from agent_gateway.common.model_selection import ModelSelection

from jiuwenswarm.server.runtime.moa_runtime import effective_moa_enabled, resolve_authorized_moa_group


_ROUTING_TIMEOUTS = (
    ("timeout_seconds", "group_routing_timeout_seconds", 360.0),
    ("stream_first_chunk_timeout", "group_stream_first_chunk_timeout_seconds", 300.0),
    ("stream_idle_timeout", "group_stream_idle_timeout_seconds", 120.0),
)


def resolve_model_group_mode(
    config: dict[str, Any], selection: ModelSelection | dict | None,
    *, mode: str, is_cron: bool = False, moa_model_enabled: bool | None = None,
) -> str:
    """Resolve single-agent model-group execution to ``none``, ``moa`` or ``failover``.

    An absent intent defaults to MoA so existing sessions keep their behavior.
    Only an explicit ``False`` selects the model-group failover path, and only
    for interactive single-agent model-group selections.
    """
    if moa_model_enabled is False:
        from agent_gateway.common.mode_matrix import deprecate_mode, is_single_agent_mode

        if is_cron or not is_single_agent_mode(deprecate_mode(mode)):
            return "none"
        if selection is None or ModelSelection.model_validate(selection).type != "model_group":
            return "none"
        return "failover"
    return "moa" if effective_moa_enabled(
        config, selection, mode=mode, is_cron=is_cron,
    ) else "none"


def _validate_model_group_routes(resolved: Any, *, label: str) -> None:
    """Validate route identity, endpoint and credentials for every group member."""
    if len({route.route_id for route in resolved.routes}) != len(resolved.routes):
        raise ValueError("Model group members must have unique route IDs")
    from jiuwenswarm.common.model_config_validation import is_placeholder_api_base

    for route in resolved.routes:
        model = route.model
        options = model.client_options
        auth = getattr(options.get("auth_mode"), "value", options.get("auth_mode"))
        api_mode = getattr(options.get("api_mode"), "value", options.get("api_mode"))
        if not model.api_base.strip() or is_placeholder_api_base(model.api_base):
            raise ValueError(f"{label} {route.route_id} has no usable API endpoint")
        requires_api_key = (
            auth not in {"none", "custom_headers", "openai_account_oauth"}
            and api_mode != "responses"
            and model.provider != "OpenAIAccount"
        )
        if requires_api_key and not model.api_key.strip():
            raise ValueError(f"{label} {route.route_id} has no API credential")


def _routing_data(group: Any, models_config: dict[str, Any]) -> dict[str, Any]:
    """Reuse the resolved routing policy, defaulting to ordered failover."""
    routing = getattr(group, "routing", None)
    if routing is None:
        routing = {}
    elif not isinstance(routing, dict):
        routing = routing.model_dump(exclude_none=True)
    routing = dict(routing)
    if not routing.get("strategy"):
        routing["strategy"] = "ordered-failover"
    for key, config_key, default in _ROUTING_TIMEOUTS:
        if routing.get(key) is not None:
            continue
        raw_timeout = models_config.get(config_key, default)
        try:
            timeout = float(raw_timeout)
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout must be positive and finite")
        except (TypeError, ValueError):
            from openjiuwen.core.common.logging import agent_logger

            agent_logger.warning(
                "Invalid model group %s value %r; using %s seconds",
                key, raw_timeout, default,
            )
            timeout = default
        routing[key] = timeout
    return routing


def _build_failover_model(group: Any, config: dict[str, Any]) -> Any:
    """Compile all routes in group order into an ordered-failover router Model."""
    from openjiuwen.core.foundation.llm.model import Model
    from openjiuwen.core.foundation.llm.routing import compile_model_selection

    routing = _routing_data(group, config.get("models") or {})
    routed_group = group.model_copy(update={"routing": routing})
    compiled = compile_model_selection(routed_group)
    stream_timeouts = {
        key: routing[key]
        for key in ("stream_first_chunk_timeout", "stream_idle_timeout")
    }
    client_config = compiled.model_client_config.model_copy(update=stream_timeouts)
    return Model(model_config=compiled.model_request_config, model_client_config=client_config)


@dataclass
class ModelGroupFailoverRuntime:
    """Fixed router model for a model group running without MoA."""

    model: Any
    fingerprint: str
    model_group_id: str


def resolve_model_group_failover(
    config: dict[str, Any], selection: ModelSelection | dict,
    *, can_access: Callable[[str, str], bool] | None = None,
    scope: str | None = None,
) -> ModelGroupFailoverRuntime:
    """Compile every enabled route in order into an ordered-failover model."""
    from openjiuwen.core.foundation.llm.routing.schema import ResolvedModelGroup

    selected = ModelSelection.model_validate(selection)
    if selected.type != "model_group":
        raise ValueError("Model group failover requires a model group selection")
    resolved = resolve_authorized_moa_group(config, selected, can_access=can_access)
    _validate_model_group_routes(resolved, label="Model group member")
    unscoped_group = ResolvedModelGroup.model_validate(resolved.model_dump())
    if scope:
        from jiuwenswarm.common.opencode_go import inject_session_into_selection

        resolved = inject_session_into_selection(resolved, scope)
    core_group = ResolvedModelGroup.model_validate(resolved.model_dump())
    routing = _routing_data(core_group, config.get("models") or {})
    fingerprint = hashlib.sha256(json.dumps(
        {
            "runtime_version": 1,
            "settings": {"model_group_id": selected.id, "routing": routing},
            "group": unscoped_group.model_dump(),
        },
        sort_keys=True, default=str,
    ).encode()).hexdigest()
    model = _build_failover_model(core_group, config)
    return ModelGroupFailoverRuntime(
        model=model, fingerprint=fingerprint, model_group_id=selected.id,
    )
