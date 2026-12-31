# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve the product's single-agent MoA configuration into runtime objects."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from copy import deepcopy
from dataclasses import dataclass, field, replace
import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any, Callable

from agent_gateway.common.model_selection import ModelSelection

from jiuwenswarm.common.browser_settings import resolve_jev_connection
from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.common.moa_config import REFERENCE_CONTEXT_POLICY_VERSION, build_moa_config_from_frontend
from jiuwenswarm.server.runtime.model_routing_registry import ModelExecutionContext, ModelSelectionResolver

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.moa_progress import MoaProgress

logger = logging.getLogger(__name__)


def read_session_model_selection(
    explicit: Any, model_name: str | None, saved: Any,
) -> ModelSelection | None:
    """Use the same selection precedence on the plan and chat paths."""
    if explicit is not None:
        return ModelSelection.model_validate(explicit)
    if model_name:
        if model_name.startswith(("model:", "model_group:")):
            kind, identifier, *route = model_name.split(":", 2)
            return ModelSelection(type=kind, id=identifier, route_id=route[0] if route else None)
        return None
    return ModelSelection.model_validate(saved) if saved is not None else None


def effective_moa_enabled(config: dict[str, Any], selection: ModelSelection | dict | None,
                          *, mode: str, is_cron: bool = False) -> bool:
    """Route interactive single-agent model groups through native admission."""
    from agent_gateway.common.mode_matrix import deprecate_mode, is_single_agent_mode

    return (
        not is_cron and is_single_agent_mode(deprecate_mode(mode)) and selection is not None
        and ModelSelection.model_validate(selection).type == "model_group"
    )


def _reference_tokenizer_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Reuse declared model tokenizers and the shared local cache, without probing."""
    from jiuwenswarm.server.runtime.tokenizer_service import (
        configured_tokenizer_profiles,
        resolve_tokenizer_cache_dir,
    )

    react_config = config.get("react")
    react_config = react_config if isinstance(react_config, dict) else {}
    context_config = react_config.get("context_engine_config")
    context_config = context_config if isinstance(context_config, dict) else {}
    configured_registry = context_config.get("tokenizer_registry")
    registry = deepcopy(configured_registry) if isinstance(configured_registry, list) else []
    known = {
        (str(item.get("provider", "")).lower(), str(item.get("model", "")).lower())
        for item in registry if isinstance(item, dict)
    }
    for profile in configured_tokenizer_profiles(config):
        if profile.spec is None:
            continue
        key = (str(profile.spec.get("provider", "")).lower(), str(profile.spec.get("model", "")).lower())
        if key not in known:
            registry.append(profile.spec)
            known.add(key)
    return {"tokenizer_registry": registry, "tokenizer_cache_dir": str(resolve_tokenizer_cache_dir(config))}


def resolve_authorized_moa_group(
    config: dict[str, Any], selection: ModelSelection | dict,
    *, can_access: Callable[[str, str], bool] | None = None,
):
    """Resolve enabled group members and recheck access without opening JEV."""
    selected = ModelSelection.model_validate(selection)
    if selected.type != "model_group":
        raise ValueError("MoA requires a model group selection")
    catalog_config = deepcopy(config)
    for group in catalog_config.get("models", {}).get("groups", []):
        if group.get("model_group_id") == selected.id:
            group["routes"] = [route for route in group.get("routes", []) if route.get("enabled") is not False]
    return ModelSelectionResolver(ModelCatalog(catalog_config)).resolve(
        ModelSelection(type="model_group", id=selected.id),
        ModelExecutionContext(can_access=can_access, single_agent_stream_defaults=True),
    )


def _resolve_moa_jev_connection(config: dict[str, Any]) -> dict[str, str] | None:
    """Resolve a locally usable JEV connection without probing the provider."""
    from jiuwenswarm.common.config import get_crypto_provider, resolve_env_vars

    try:
        connection = resolve_jev_connection(config, resolve_value=resolve_env_vars)
    except ValueError:
        return None
    crypto = get_crypto_provider()
    if crypto is not None:
        try:
            connection["api_key"] = crypto.decrypt(connection["api_key"])
        except Exception:
            return None
    api_key = connection["api_key"]
    return connection if isinstance(api_key, str) and api_key.strip() else None


def resolve_moa_settings(config: dict[str, Any], selection: ModelSelection | dict,
                         *, can_access: Callable[[str, str], bool] | None = None,
                         scope: str | None = None):
    """Compile the selected group; its first enabled route owns aggregation."""
    from jiuwenswarm.common.config import resolve_env_vars

    selected = ModelSelection.model_validate(selection)
    resolved = resolve_authorized_moa_group(config, selected, can_access=can_access)
    from openjiuwen.core.foundation.llm.routing.schema import ResolvedModelGroup

    # Fingerprint the resolution *before* the per-request session header goes
    # in. The header is derived from the request scope, so hashing it would
    # make the fingerprint differ between the scoped build and the unscoped
    # re-validation the adapter performs on every turn -- and every turn would
    # then tear down and rebuild the group.
    # Deliberately unconditional, including when `scope` is None: the round
    # trip is what gives the scoped and unscoped calls the same normalized
    # shape to hash. Fingerprinting `resolved` directly on the unscoped path
    # produces a different digest than the scoped build does, which is the
    # disagreement this whole snapshot exists to prevent.
    unscoped_group = ResolvedModelGroup.model_validate(resolved.model_dump())
    if scope:
        from jiuwenswarm.common.opencode_go import inject_session_into_selection

        resolved = inject_session_into_selection(resolved, scope)
    if len({route.route_id for route in resolved.routes}) != len(resolved.routes):
        raise ValueError("Model group members must have unique route IDs")
    from jiuwenswarm.common.model_config_validation import is_placeholder_api_base

    for route in resolved.routes:
        model = route.model
        options = model.client_options
        auth = getattr(options.get("auth_mode"), "value", options.get("auth_mode"))
        api_mode = getattr(options.get("api_mode"), "value", options.get("api_mode"))
        if not model.api_base.strip() or is_placeholder_api_base(model.api_base):
            raise ValueError(f"MoA member {route.route_id} has no usable API endpoint")
        requires_api_key = (
            auth not in {"none", "custom_headers", "openai_account_oauth"}
            and api_mode != "responses"
            and model.provider != "OpenAIAccount"
        )
        if requires_api_key and not model.api_key.strip():
            raise ValueError(f"MoA member {route.route_id} has no API credential")
    core_group = ResolvedModelGroup.model_validate(resolved.model_dump())
    candidate: dict[str, Any] = {"model_group_id": selected.id, "aggregator_route_id": core_group.routes[0].route_id}
    if len(core_group.routes) > 1:
        from openjiuwen.harness.moa import VerifierConfig

        connection = _resolve_moa_jev_connection(config)
        experimental = build_moa_config_from_frontend(
            {}, config, resolve_value=resolve_env_vars, validate_connection=False,
        )
        settings = experimental["multi_model_collaboration"]
        verifier = {"type": "group_model", "interval": settings["verifier_interval"]}
        if connection is None and hasattr(VerifierConfig, "consultation_on_demand"):
            verifier["consultation_on_demand"] = True

        consultation_skill_dir = None
        # The legacy verifier rejects a consultation Skill directory.
        if connection is not None or verifier.get("consultation_on_demand"):
            from jiuwenswarm.server.runtime.moa_policy import ConsultationPolicyStore

            store = ConsultationPolicyStore()
            consultation_skill_dir = str(store.root.resolve() / store.directory.name)
        candidate.update({
            "consultation_skill_dir": consultation_skill_dir,
            "verifier": verifier,
            "persist_reference_proposals": settings["persist_reference_proposals"],
            "reference_timeout": settings["reference_timeout"],
            "reference_first_output_timeout": settings["reference_first_output_timeout"],
            "reference_idle_timeout": settings["reference_idle_timeout"],
            "reference_max_tokens": settings["reference_max_tokens"],
            "transient_max_attempts": settings["transient_max_attempts"],
            "reference_transport": settings["reference_transport"],
            "reference_context": {
                "policy": settings["reference_context_policy"],
                "version": REFERENCE_CONTEXT_POLICY_VERSION,
                "window_fallback": settings["reference_context_window_fallback"],
                "budget_ratio": settings["reference_context_budget_ratio"],
                "tokenizer_config": _reference_tokenizer_settings(config),
            },
        })
        if connection is not None:
            candidate["jev"] = connection
            verifier.update({
                "type": "jev",
                "execution_score_threshold": settings["execution_score_threshold"],
                "proposal_score_threshold": settings["proposal_score_threshold"],
            })
    fingerprint = hashlib.sha256(json.dumps(
        {"runtime_version": 6, "settings": candidate, "group": unscoped_group.model_dump()},
        sort_keys=True, default=str,
    ).encode()).hexdigest()
    return candidate, core_group, fingerprint


def moa_status(config: dict[str, Any], selection: ModelSelection | dict | None = None) -> dict[str, Any]:
    """Compatibility readiness DTO; a selected group is now required."""
    try:
        from openjiuwen.core.foundation.llm.routing import get_model_group_models

        _, group, _ = resolve_moa_settings(config, selection)
        aggregator = get_model_group_models(group)[0]
        model_id = group.routes[0].model.model_id
        entry = ModelCatalog(config).get_model(model_id)["entry"]
        return {
            "configured": True,
            "aggregator_model_name": aggregator.model_name,
            "aggregator_alias": str(entry.get("alias") or ""),
        }
    except Exception:
        return {"configured": False}


@dataclass
class MoARuntime:
    aggregator: Any
    config: Any
    fingerprint: str
    model_name: str
    _jev_client: Any = field(default=None, repr=False)
    progress: MoaProgress | None = field(default=None, repr=False)
    model_group_id: str = ""
    _close_task: asyncio.Task | None = field(default=None, init=False, repr=False)

    async def aclose(self) -> None:
        """Close the owned transport once, settling it before propagating cancellation."""
        if self.progress is not None:
            self.progress.close()
        if self._jev_client is None:
            return
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._jev_client.aclose())
        cancelled = False
        while not self._close_task.done():
            try:
                await asyncio.shield(self._close_task)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                # Read the settled task below so an earlier cancellation wins.
                break
        if cancelled:
            try:
                self._close_task.result()
            except Exception:
                from openjiuwen.core.common.logging import agent_logger

                agent_logger.warning("MoA transport cleanup failed: reason=transport_close_failed")
            raise asyncio.CancelledError
        self._close_task.result()


async def build_moa_runtime(config: dict[str, Any], selection: ModelSelection | dict,
                            *, can_access: Callable[[str, str], bool] | None = None,
                            scope: str | None = None, allow_anthropic_text: bool = False) -> MoARuntime:
    from openjiuwen.core.foundation.llm.routing import get_model_group_models
    from openjiuwen.harness.moa import JevConfig, MoAConfig, VerifierConfig

    candidate, group, fingerprint = resolve_moa_settings(
        config, selection, can_access=can_access, scope=scope,
    )
    members = get_model_group_models(group)
    aggregator = members[0]
    if len(members) == 1:
        return MoARuntime(
            aggregator=aggregator.model, config=None,
            fingerprint=fingerprint, model_name=aggregator.model_name,
        )

    from jiuwenswarm.server.runtime.moa_progress import (
        MoaProgress,
        ProgressJevSystemOneClient,
        ProgressLlmVerifierScorer,
        ReferenceProgressModel,
    )

    verifier = candidate["verifier"]
    consultation_skill_dir = candidate["consultation_skill_dir"]
    on_demand = verifier.get("consultation_on_demand", False)
    skip_initial_consultation = False
    if consultation_skill_dir is not None:
        from pathlib import Path
        from jiuwenswarm.server.runtime.moa_policy import ConsultationPolicyStore

        try:
            await asyncio.to_thread(ConsultationPolicyStore(Path(consultation_skill_dir).parent).initialize)
        except (OSError, ValueError) as exc:
            if verifier["type"] != "group_model":
                raise
            logger.warning(
                "MoA consultation policy initialization failed (%s). Continuing without the consultation Skill.",
                type(exc).__name__,
            )
            # Keep the requested fingerprint so later turns can reuse this fallback.
            consultation_skill_dir = None
            on_demand = False
            skip_initial_consultation = hasattr(VerifierConfig, "skip_initial_consultation")
    progress = MoaProgress()
    from jiuwenswarm.server.runtime.reference_context import ConversationReferenceContextBuilder

    context_settings = candidate["reference_context"]
    context_builder = None
    if context_settings["policy"] == "conversation":
        context_builder = ConversationReferenceContextBuilder(
            max_output_tokens=candidate["reference_max_tokens"],
            fallback_window=context_settings["window_fallback"],
            budget_ratio=context_settings["budget_ratio"],
            tokenizer_config=context_settings["tokenizer_config"],
        )
    references = tuple(
        ReferenceProgressModel(
            member.model, progress, reference_timeout=candidate["reference_timeout"],
            reference_first_output_timeout=candidate["reference_first_output_timeout"],
            reference_idle_timeout=candidate["reference_idle_timeout"],
            reference_max_tokens=candidate["reference_max_tokens"],
            transient_max_attempts=candidate["transient_max_attempts"],
            reference_transport=candidate["reference_transport"],
            route_id=member.route_id, model_id=member.model_id,
        ) for member in members[1:]
    )
    if verifier["type"] == "group_model":
        from openjiuwen.core.common.exception.errors import BaseError
        from openjiuwen.core.foundation.llm.reasoning import resolve_reasoning_protocol
        from jiuwenswarm.runtime.events import MoARequestPreparationError

        runtime = MoARuntime(
            aggregator.model, None, fingerprint, aggregator.model_name,
            progress=progress, model_group_id=candidate["model_group_id"],
        )
        if (
            allow_anthropic_text
            and resolve_reasoning_protocol(aggregator.model.model_client_config) == "anthropic_messages"
        ):
            # Keep the original configuration error on cores predating text scoring.
            factory = getattr(ProgressLlmVerifierScorer, "for_anthropic_text", ProgressLlmVerifierScorer)
            try:
                scorer = factory(model=aggregator.model)
            except BaseError as exc:
                raise MoARequestPreparationError(str(exc), code=exc.code) from exc
        else:
            scorer = ProgressLlmVerifierScorer(model=aggregator.model)
        scorer.progress = progress
        verifier_config = VerifierConfig(interval=verifier["interval"], n_evaluations=3)
        if on_demand:
            verifier_config = replace(verifier_config, consultation_on_demand=True)
        elif skip_initial_consultation:
            verifier_config = replace(verifier_config, skip_initial_consultation=True)
        runtime.config = MoAConfig(
            reference_models=references, mode="verifier_routed", scorer=scorer,
            verifier=verifier_config,
            persist_reference_proposals=candidate["persist_reference_proposals"],
            reference_timeout=candidate["reference_timeout"] + 5.0,
            reference_context_builder=context_builder,
            consultation_skill_dir=consultation_skill_dir,
        )
        return runtime

    async with AsyncExitStack() as resources:
        client = ProgressJevSystemOneClient(
            **candidate["jev"], transient_max_attempts=candidate["transient_max_attempts"],
        )
        client.progress = progress
        runtime = MoARuntime(
            aggregator.model, None, fingerprint, aggregator.model_name, _jev_client=client,
            progress=progress, model_group_id=candidate["model_group_id"],
        )

        async def close_on_failure(exc_type, _exc, _traceback):
            try:
                await runtime.aclose()
            except Exception:
                from openjiuwen.core.common.logging import agent_logger

                agent_logger.warning("MoA transport cleanup failed: reason=transport_close_failed")
                if exc_type is None:
                    raise
            return False

        resources.push_async_exit(close_on_failure)
        runtime.config = MoAConfig(
            reference_models=references, mode="jev_routed",
            jev=JevConfig(
                client=client, interval=verifier["interval"],
                execution_score_threshold=verifier["execution_score_threshold"],
                proposal_score_threshold=verifier["proposal_score_threshold"],
            ),
            persist_reference_proposals=candidate["persist_reference_proposals"],
            reference_timeout=candidate["reference_timeout"] + 5.0,
            reference_context_builder=context_builder,
            consultation_skill_dir=consultation_skill_dir,
        )
        resources.pop_all()
        return runtime
