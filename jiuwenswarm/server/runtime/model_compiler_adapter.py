"""Thin boundary from JiuwenSwarm resolved DTOs to agent-core's compiler."""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.common.model_selection import (
    ResolvedModel,
    ResolvedModelGroup,
    ResolvedSelection,
)

from jiuwenswarm.common.model_errors import (
    MODEL_RUNTIME_UNAVAILABLE,
    ModelSelectionError,
)
from jiuwenswarm.common.reasoning_injector import inject_reasoning_params

logger = logging.getLogger(__name__)


def _core_request_config(values: dict[str, Any]) -> dict[str, Any]:
    # Translate Swarm's UI hint before Core merges request layers. Core owns
    # provider wire formats; reasoning_level is not part of its request schema.
    return inject_reasoning_params(model_client_config={}, model_config_obj=values)


def _core_model_data(model: ResolvedModel) -> dict[str, Any]:
    data = model.model_dump()
    data["request_defaults"] = _core_request_config(model.request_defaults)
    return data


def compile_model_selection(resolved: ResolvedSelection) -> Any:
    try:
        from openjiuwen.core.foundation.llm.routing.compiler import (
            compile_model_selection as compile_core,
        )
        from openjiuwen.core.foundation.llm.routing.schema import (
            ResolvedModel as CoreModel,
        )
        from openjiuwen.core.foundation.llm.routing.schema import (
            ResolvedModelGroup as CoreGroup,
        )
        from openjiuwen.core.foundation.llm.routing.schema import (
            ResolvedRoute as CoreRoute,
        )
    except ImportError as exc:
        raise ModelSelectionError(
            MODEL_RUNTIME_UNAVAILABLE,
            "agent-core model-selection compiler is unavailable",
        ) from exc
    if isinstance(resolved, ResolvedModel):
        core = CoreModel(**_core_model_data(resolved))
    else:
        routes = [
            CoreRoute(
                route_id=r.route_id,
                model=CoreModel(**_core_model_data(r.model)),
                enabled=r.enabled,
                request_overrides=_core_request_config(r.request_overrides),
                tpm=r.tpm,
                rpm=r.rpm,
                timeout=r.timeout,
            )
            for r in resolved.routes
        ]
        core = CoreGroup(
            model_group_id=resolved.model_group_id,
            routes=routes,
            request_config=_core_request_config(resolved.request_config),
            routing=resolved.routing,
        )
    return compile_core(core)


def build_model_from_selection(resolved: ResolvedSelection) -> Any:
    from jiuwenswarm.server.runtime.model_transport import build_runtime_model

    # Single-Agent uses a manual pool; Team compiles the original routing directly.
    if isinstance(resolved, ResolvedModelGroup):
        resolved = resolved.model_copy(update={"routing": {}})
    compiled = compile_model_selection(resolved)
    return build_runtime_model(
        model_client_config=compiled.model_client_config,
        model_config=compiled.model_request_config,
    )


def prime_evaluation_model_client() -> None:
    """Initialize the default shared OpenAI transport without sending an HTTP request."""
    from jiuwenswarm.common.eval_mode import is_eval_mode
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_eval_mode() or is_enterprise():
        return
    try:
        from openjiuwen.core.foundation.llm.model_clients.openai_model_client import (
            OpenAIModelClient,
        )

        from jiuwenswarm.common.model_routing_registry import (
            ModelExecutionContext,
            ModelSelectionResolver,
        )

        resolved = ModelSelectionResolver().resolve(None, ModelExecutionContext())
        if (
            not isinstance(resolved, ResolvedModel)
            or resolved.source != "defaults"
            or resolved.provider.lower() != "openai"
        ):
            return
        model = build_model_from_selection(resolved)
        client = model._client  # pylint: disable=protected-access
        # Core owns the cache identity, client lifecycle and per-request fallback.
        if (
            type(client) is OpenAIModelClient  # pylint: disable=huawei-unidiomatic-typecheck
            and client._use_shared_client()  # pylint: disable=protected-access
        ):
            client._create_async_openai_client()  # pylint: disable=protected-access
            logger.debug("Evaluation model client primed in the shared cache")
    except Exception:  # noqa: BLE001 - initialization remains available on demand
        logger.debug("Evaluation model client warmup deferred to first use")
