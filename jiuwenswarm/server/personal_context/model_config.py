# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compile PCS models with the host catalog and one configuration snapshot."""

from typing import Any

from agent_gateway.common.model_selection import ModelSelection
from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.common.model_routing_registry import ModelSelectionResolver
from jiuwenswarm.common.opencode_go import SCOPE_AUX, inject_session_header, inject_session_into_selection
from jiuwenswarm.common.openrouter_attribution import inject_attribution_headers
from jiuwenswarm.common.reasoning_config import resolve_endpoint_profile_override
from jiuwenswarm.common.reasoning_injector import build_reasoning_model_request_kwargs
from jiuwenswarm.server.runtime.model_compiler_adapter import compile_model_selection


def _legacy_model_configs(
    entry: dict, swarm_config: dict[str, Any],
) -> tuple[ModelClientConfig, ModelRequestConfig]:
    # The legacy chat builder returns a live Model. PCS only validates configs here.
    client = dict(entry["model_client_config"])
    name = str(client.pop("model_name")).strip()
    request = entry["model_config_obj"]
    models = swarm_config.get("models") or {}
    defaults = models.get("defaults")
    configured = (isinstance(defaults, list) and bool(defaults)) or isinstance(models.get("default"), dict)
    if configured and request.get("_source") != "agentos":
        inject_attribution_headers(client)
    client["client_provider"] = client.get("client_provider") or "OpenAI"
    if not client.get("endpoint_profile"):
        profile = resolve_endpoint_profile_override(client.get("api_base") or client.get("base_url"))
        if profile:
            client["endpoint_profile"] = profile
    client = inject_session_header(client, SCOPE_AUX)
    config = build_reasoning_model_request_kwargs(
        model_client_config=client, model_config_obj=request, model_name=name,
    )
    return ModelClientConfig(**client), ModelRequestConfig(**config)


def compile_model_entry(
    entry: dict, swarm_config: dict[str, Any],
) -> tuple[ModelClientConfig, ModelRequestConfig]:
    """Share the official ID and legacy compilation paths without rereading config."""
    model_id = str(entry.get("model_id") or "").strip()
    resolved = None
    if model_id:
        catalog = ModelCatalog(swarm_config)
        selection = ModelSelection(type="model", id=model_id)
        if catalog.has_selection(selection):
            resolved = ModelSelectionResolver(catalog).resolve(selection)
    if resolved is None:
        client, config = _legacy_model_configs(entry, swarm_config)
    else:
        compiled = compile_model_selection(inject_session_into_selection(resolved, SCOPE_AUX))
        client, config = compiled.model_client_config, compiled.model_request_config
    return client, config
