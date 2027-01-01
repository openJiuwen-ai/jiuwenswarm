"""Validation for the model catalog and model-group request patches."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from pydantic import TypeAdapter, ValidationError

from jiuwenswarm.common.context_window import parse_positive_int
from jiuwenswarm.common.custom_reasoning import (
    check_no_overrides,
    client_plan,
    get_profile,
    invalid_profile,
)
from jiuwenswarm.common.model_error_messages import is_non_retryable_model_error
from jiuwenswarm.common.model_errors import MODEL_GROUP_INVALID, ModelSelectionError

logger = logging.getLogger(__name__)

PLACEHOLDER_API_BASES = frozenset({"https://example.com/compatible-mode/v1"})
EXAMPLE_DOMAINS = frozenset({"example.com", "example.org", "example.net"})
PLACEHOLDER_MODEL_NAMES = frozenset({"your-model-name"})
PLACEHOLDER_API_KEYS = frozenset({"sk-xxxxxxxxx"})
_MODEL_BOOL_ADAPTER = TypeAdapter(bool)
_ENV_REFERENCE = re.compile(r"\$\{[^{}]+\}")
MODEL_STREAM_TIMEOUT_FIELDS = ("stream_first_chunk_timeout", "stream_idle_timeout")
MODEL_TIMEOUT_FIELDS = ("timeout", *MODEL_STREAM_TIMEOUT_FIELDS)


def apply_global_model_stream_timeouts(client: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
    """Apply single-agent defaults in memory, preserving explicit per-model values.

    Team routing has its own settings and must not use these defaults.
    """
    result = dict(client)
    models = config.get("models")
    if isinstance(models, Mapping):
        errors = _global_stream_timeout_errors(models)
        if errors:
            raise ValueError("; ".join(errors))
        for key in MODEL_STREAM_TIMEOUT_FIELDS:
            if key in models and key not in result:
                result[key] = models[key]
    return result


def apply_global_stream_timeouts_to_entries(entries: Sequence[Any], config: Mapping[str, Any]) -> list[Any]:
    """Prepare shared background model entries without changing persisted settings."""
    result = []
    for entry in entries:
        if not isinstance(entry, dict):
            result.append(entry)
            continue
        copied = deepcopy(entry)
        client = copied.get("model_client_config")
        if isinstance(client, dict):
            copied["model_client_config"] = apply_global_model_stream_timeouts(client, config)
        result.append(copied)
    return result


def parse_model_timeout(value: Any) -> float | None:
    """Parse finite positive timeout seconds from YAML, environment or RPC input."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        seconds = float(value)
    except (ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _has_env_reference(value: Any) -> bool:
    return isinstance(value, str) and _ENV_REFERENCE.search(value) is not None


def invalid_model_execution_fields(
    client: Mapping[str, Any], request: Mapping[str, Any],
) -> dict[tuple[str, str], str]:
    """Find invalid execution fields while allowing persisted environment references."""
    errors = {}
    for key in MODEL_TIMEOUT_FIELDS:
        if key not in client:
            continue
        value = client[key]
        if value is None and key in MODEL_STREAM_TIMEOUT_FIELDS:
            continue
        if parse_model_timeout(value) is None and not _has_env_reference(value):
            suffix = " or null" if key in MODEL_STREAM_TIMEOUT_FIELDS else ""
            errors["model_client_config", key] = f"must be a positive finite number{suffix}"
    max_tokens = request.get("max_tokens")
    if max_tokens is not None and parse_positive_int(max_tokens) is None and not _has_env_reference(max_tokens):
        errors["model_config_obj", "max_tokens"] = "must be a positive integer or null"
    return errors


def _global_stream_timeout_errors(models: Mapping[str, Any]) -> list[str]:
    settings = {key: models[key] for key in MODEL_STREAM_TIMEOUT_FIELDS if key in models}
    return [
        f"models.{key} {reason}"
        for (_, key), reason in invalid_model_execution_fields(settings, {}).items()
    ]


def parse_model_bool(value: Any) -> bool | None:
    """Interpret model booleans consistently across YAML, environment and RPC input."""
    try:
        return _MODEL_BOOL_ADAPTER.validate_python(value)
    except ValidationError:
        return None


def is_valid_model_vision_config(value: Any) -> bool:
    """Allow unresolved environment references in persisted vision settings."""
    return (
        value is None
        or parse_model_bool(value) is not None
        or _has_env_reference(value)
    )


@dataclass(frozen=True)
class ModelProbeResult:
    """Successful model connection probe and its user-visible content."""

    response: Any
    content: str


def _model_probe_output(response: Any) -> tuple[str, bool]:
    """Extract display content and decide whether a probe produced output."""
    if hasattr(response, "content"):
        content = response.content
    elif isinstance(response, dict):
        content = response.get("content", "")
    else:
        content = "" if response is None else str(response)

    if isinstance(response, dict):
        reasoning_content = response.get("reasoning_content")
    else:
        reasoning_content = getattr(response, "reasoning_content", None)

    # Reasoning models may spend the small probe budget entirely on
    # reasoning_content and leave the normal content field empty.
    has_text_output = any(
        isinstance(value, str) and bool(value.strip())
        for value in (content, reasoning_content)
    )

    # Some backends report thinking in a field the client does not map (for
    # example, Ollama's "reasoning"). Generated-token usage still proves that
    # the endpoint, credentials, and model are valid.
    usage = (
        response.get("usage_metadata")
        if isinstance(response, dict)
        else getattr(response, "usage_metadata", None)
    )
    output_tokens = (
        usage.get("output_tokens")
        if isinstance(usage, dict)
        else getattr(usage, "output_tokens", None)
    )
    has_output = has_text_output or (
        isinstance(output_tokens, (int, float)) and output_tokens > 0
    )
    return content if isinstance(content, str) else "", has_output


async def probe_model_connection(
    model: Any,
    *,
    token_limits: Sequence[int] = (3, 16),
    invoke_kwargs: Mapping[str, Any] | None = None,
    timeout_seconds: float | None = None,
    log_context: str = "model connection probe",
) -> ModelProbeResult:
    """Probe a model using each output-token allowance until one succeeds.

    Both an invocation exception and a response without content, reasoning, or
    generated-token usage count as a failed attempt. The final failure is
    raised to the caller so each subsystem can format its own error response.
    ``timeout_seconds`` bounds each complete invocation even when a model
    client ignores its own timeout setting.
    """
    extra_kwargs = dict(invoke_kwargs or {})
    limits = tuple(token_limits)
    if not limits:
        raise ValueError("token_limits must contain at least one value")

    for attempt, max_tokens in enumerate(limits):
        try:
            invocation = model.invoke(
                messages=[{"role": "user", "content": "Hi"}],
                max_tokens=max_tokens,
                **extra_kwargs,
            )
            response = (
                await invocation
                if timeout_seconds is None
                else await asyncio.wait_for(invocation, timeout=timeout_seconds)
            )
            content, has_output = _model_probe_output(response)
            if not has_output:
                raise ValueError("Empty response from model")
            return ModelProbeResult(response=response, content=content)
        except Exception as exc:  # noqa: BLE001
            # 欠费、鉴权失败、模型不存在是永久性错误：换一个 max_tokens 再试
            # 只会多等一轮、多打一条同样的失败日志，直接反馈给用户更快。
            if is_non_retryable_model_error(exc):
                logger.info(
                    "[%s] non-retryable model error, aborting probe: %s",
                    log_context,
                    exc,
                )
                raise
            if attempt + 1 >= len(limits):
                raise
            next_max_tokens = limits[attempt + 1]
            logger.info(
                "[%s] max_tokens=%d failed, retrying with %d: %s",
                log_context,
                max_tokens,
                next_max_tokens,
                exc,
            )

    raise AssertionError("model probe attempts unexpectedly exhausted")


def is_placeholder_api_base(api_base: str) -> bool:
    value = str(api_base or "").strip()
    if not value:
        return False
    if value in PLACEHOLDER_API_BASES:
        return True
    try:
        host = urlparse(value).hostname or ""
    except Exception:
        return False
    return bool(host) and any(host == domain or host.endswith(f".{domain}") for domain in EXAMPLE_DOMAINS)


def is_placeholder_model_entry(mcc: dict | None) -> bool:
    mcc = mcc or {}
    return (
        is_placeholder_api_base(str(mcc.get("api_base", "") or "").strip())
        or str(mcc.get("model_name", "") or "").strip() in PLACEHOLDER_MODEL_NAMES
        or str(mcc.get("api_key", "") or "").strip() in PLACEHOLDER_API_KEYS
    )


def model_client_unusable_reason(client: Any) -> str | None:
    """Classify a configured model client that cannot back a chat model.

    Returns ``"placeholder"`` / ``"incomplete"`` / ``"invalid"``, or ``None``
    when core's ``ModelClientConfig`` accepts the client.
    """
    client = client if isinstance(client, dict) else {}
    if is_placeholder_model_entry(client):
        return "placeholder"
    if not all(isinstance(client.get(key), str) and str(client.get(key)).strip()
               for key in ("model_name", "api_base", "client_provider")):
        return "incomplete"
    try:
        # Reuse core's provider/authentication validation without making a model call.
        from openjiuwen.core.common.exception.errors import BaseError
        from openjiuwen.core.foundation.llm import ModelClientConfig

        ModelClientConfig(**client)
    except (BaseError, ValueError, TypeError):
        return "invalid"
    return None


def model_client_config_view(mcc: Any) -> dict[str, Any]:
    if isinstance(mcc, dict):
        return {key: mcc.get(key, "") or "" for key in ("api_base", "api_key", "model_name")}
    return {key: getattr(mcc, key, None) or "" for key in ("api_base", "api_key", "model_name")}


FORBIDDEN_REQUEST_KEYS = frozenset({
    "model", "messages", "tools", "stream", "api_key", "api_base",
    "provider", "client_provider", "client_id", "strategy", "num_retries",
    "timeout_seconds", "enable_health_check", "health_check_interval_seconds",
    "enable_observability", "context_window", "_source",
})


def _validate_patch(value: Any, location: str, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append(f"{location} must be an object")
        return
    forbidden = sorted(set(value).intersection(FORBIDDEN_REQUEST_KEYS))
    if forbidden:
        errors.append(f"{location} contains forbidden fields: {', '.join(forbidden)}")


def vendor_provider_error(client_cfg: Any) -> str | None:
    """Return why an OpenCode Go entry names the wrong transport, else ``None``.

    OpenCode Go is an OpenAI-compatible dialect, and the runtime decides it
    belongs by ``vendor_key`` alone: ``is_opencode_go_client_config`` never
    looks at ``client_provider``. An entry that pairs the vendor key with
    another transport therefore gets the ``x-opencode-session`` header injected
    into a protocol that never asked for it, and fails authentication or
    routing in a way the header's shape does not explain.

    Both save paths - the Web panel and the TUI command - call this, so the
    rule is enforced wherever a catalog is written rather than only on the
    path that happened to be remembered. The comparison mirrors the TUI's
    historical check: case-insensitive against the provider enum, and blank
    when unset so a legacy entry keeps its previous meaning.

    Args:
        client_cfg: A ``model_client_config`` mapping, or anything else.

    Returns:
        A user-facing error message, or ``None`` when the pairing is valid.
    """
    # Imported here rather than at module scope: this module is loaded by the
    # config validation entry points, and opencode_go pulls in the gateway
    # selection schema and the config loader, which would close a cycle.
    from jiuwenswarm.common.config import resolve_env_vars
    from jiuwenswarm.common.opencode_go import is_opencode_go_client_config

    if not isinstance(client_cfg, Mapping) or not is_opencode_go_client_config(
        dict(client_cfg)
    ):
        return None
    from openjiuwen.core.foundation.llm.schema.config import ProviderType

    raw = resolve_env_vars(str(client_cfg.get("client_provider") or "")).strip()
    if not raw:
        # No transport named at all: the persisted entry keeps whatever the
        # previous save wrote, so there is nothing yet to contradict.
        return None
    known = {provider.value.lower(): provider.value for provider in ProviderType}
    provider = known.get(raw.lower(), raw)
    if provider != ProviderType.OpenAI.value:
        return "OpenCode Go models require model_provider OpenAI"
    return None


def _validate_model_detail(entry: dict[str, Any], location: str, errors: list[str]) -> None:
    detail = entry.get("model_detail")
    if detail is None:
        return
    if not isinstance(detail, dict):
        errors.append(f"{location}.model_detail must be an object")
        return
    for key in ("fallback_tag", "model_description"):
        value = detail.get(key)
        if value is not None and not isinstance(value, str):
            errors.append(f"{location}.model_detail.{key} must be a string")


def _validate_routing(value: Any, location: str, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append(f"{location} must be an object")
        return
    strategy = value.get("strategy")
    if strategy not in (None, "ordered-failover", "tag-filtered"):
        errors.append(f"{location}.strategy is invalid")
    retries = value.get("num_retries")
    if retries is not None:
        invalid_type = not isinstance(retries, int) or isinstance(retries, bool)
        if invalid_type or retries < 0:
            errors.append(f"{location}.num_retries must be a non-negative integer")
    strategy_kwargs = value.get("strategy_kwargs")
    if strategy_kwargs is not None and not isinstance(strategy_kwargs, dict):
        errors.append(f"{location}.strategy_kwargs must be an object")
    for key in ("timeout_seconds", *MODEL_STREAM_TIMEOUT_FIELDS):
        timeout = value.get(key)
        if timeout is not None and parse_model_timeout(timeout) is None:
            errors.append(f"{location}.{key} must be a positive finite number")
    # Recognized legacy strategies are accepted for upgrade compatibility,
    # but are neither executed nor forwarded to Core in model-pool mode.


def validate_profile_budget(client: Mapping[str, Any], request: Mapping[str, Any]) -> None:
    """Require room for the answer in addition to a custom thinking budget."""
    plan = client_plan(client)
    if plan is None:
        return
    native_budget = plan.sdk_params.get("thinking", {}).get("budget_tokens")
    budget = plan.extra_body.get("thinking_budget") or native_budget
    limit = parse_positive_int(request.get("max_tokens"))
    if budget and limit and limit <= budget:
        raise invalid_profile()


def validate_profile_route(
    client: Mapping[str, Any],
    group_request: Mapping[str, Any] | None,
    route_overrides: Mapping[str, Any] | None,
) -> None:
    """Check the last non-null output limit, matching Core's model, group, route order."""
    check_no_overrides(group_request)
    check_no_overrides(route_overrides)
    # The model's own limit was checked independently. A route may raise a lower group cap.
    for layer in (route_overrides, group_request):
        if isinstance(layer, Mapping) and layer.get("max_tokens") is not None:
            validate_profile_budget(client, layer)
            return


def validate_models_config(models: dict[str, Any]) -> list[str]:
    try:
        return _validate_models_config(models)
    except ModelSelectionError as exc:
        return [str(exc)]


def _validate_models_config(models: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not isinstance(models, dict):
        return ["models must be an object"]
    errors.extend(_global_stream_timeout_errors(models))
    defaults = models.get("defaults") or []
    agentos = models.get("agentos") or []
    groups = models.get("groups") or []
    if not all(isinstance(v, list) for v in (defaults, agentos, groups)):
        return ["models.defaults, models.agentos and models.groups must be arrays"]

    model_ids: set[str] = set()
    custom_clients: dict[str, Mapping[str, Any]] = {}
    for source, entries in (("defaults", defaults), ("agentos", agentos)):
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                errors.append(f"{source}[{index}] must be an object")
                continue
            model_id = str(entry.get("model_id") or "").strip()
            if not model_id:
                errors.append(f"{source}[{index}].model_id is required")
            elif model_id in model_ids:
                errors.append(f"duplicate model_id: {model_id}")
            else:
                model_ids.add(model_id)
            # Legacy defaults are scoped to each model name, not the entire
            # catalog. Preserve those flags when adding stable IDs.
            if source == "agentos" and entry.get("is_default") is True:
                errors.append(f"agentos[{index}] cannot be default")
            for key in ("model_client_config", "model_config_obj"):
                value = entry.get(key)
                if value is not None and not isinstance(value, dict):
                    errors.append(f"{source}[{index}].{key} must be an object")
            client = entry.get("model_client_config")
            request = entry.get("model_config_obj")
            execution_errors = invalid_model_execution_fields(
                client if isinstance(client, dict) else {}, request if isinstance(request, dict) else {},
            )
            for (section, key), reason in execution_errors.items():
                errors.append(f"{source}[{index}].{section}.{key} {reason}")
            if isinstance(client, dict):
                for key in ("model_name", "api_base", "api_key", "client_provider"):
                    value = client.get(key)
                    if value is not None and not isinstance(value, str):
                        errors.append(f"{source}[{index}].model_client_config.{key} must be a string")
                headers = client.get("custom_headers")
                if headers is not None and not isinstance(headers, (str, dict)):
                    errors.append(
                        f"{source}[{index}].model_client_config.custom_headers must be an object or JSON string"
                    )
                if not is_valid_model_vision_config(client.get("supports_vision")):
                    errors.append(
                        f"{source}[{index}].model_client_config.supports_vision must be a boolean or null"
                    )
                if get_profile(client) is not None:
                    if source != "defaults" or entry.get("vendor_key") or entry.get("plan"):
                        raise invalid_profile()
                    check_no_overrides(request)
                    validate_profile_budget(client, request if isinstance(request, dict) else {})
                    custom_clients[model_id] = client
                reason = vendor_provider_error(client)
                if reason:
                    errors.append(f"{source}[{index}].model_client_config: {reason}")
            _validate_model_detail(entry, f"{source}[{index}]", errors)

    group_ids: set[str] = set()
    default_groups = 0
    for index, group in enumerate(groups):
        if not isinstance(group, dict):
            errors.append(f"groups[{index}] must be an object")
            continue
        group_id = str(group.get("model_group_id") or "").strip()
        if not group_id:
            errors.append(f"groups[{index}].model_group_id is required")
        elif group_id in group_ids:
            errors.append(f"duplicate model_group_id: {group_id}")
        else:
            group_ids.add(group_id)
        if group.get("is_default") is True:
            default_groups += 1
            if group.get("enabled") is False:
                errors.append(f"default model group {group_id!r} is disabled")
        routes = group.get("routes")
        if not isinstance(routes, list) or not routes:
            errors.append(f"model group {group_id!r} must contain at least one route")
            routes = []
        route_ids: set[str] = set()
        for route_index, route in enumerate(routes):
            if not isinstance(route, dict):
                errors.append(f"group {group_id!r} route[{route_index}] must be an object")
                continue
            route_id = str(route.get("route_id") or "").strip()
            model_id = str(route.get("model_id") or "").strip()
            if "enabled" in route and not isinstance(route["enabled"], bool):
                errors.append(f"group {group_id!r} route {route_id!r}.enabled must be a boolean")
            if not route_id:
                errors.append(f"group {group_id!r} route[{route_index}].route_id is required")
            elif route_id in route_ids:
                errors.append(f"group {group_id!r} has duplicate route_id {route_id!r}")
            route_ids.add(route_id)
            if model_id not in model_ids:
                errors.append(f"group {group_id!r} references missing model_id {model_id!r}")
            if model_id in custom_clients:
                validate_profile_route(
                    custom_clients[model_id], group.get("request_config"), route.get("request_overrides"),
                )
            _validate_patch(route.get("request_overrides"), f"group {group_id!r} route {route_id!r}", errors)
        _validate_patch(group.get("request_config"), f"group {group_id!r}.request_config", errors)
        _validate_routing(group.get("routing"), f"group {group_id!r}.routing", errors)
    if default_groups > 1:
        errors.append("at most one default model group is allowed")
    return errors


def raise_if_invalid(models: dict[str, Any]) -> None:
    errors = _validate_models_config(models)
    if errors:
        raise ModelSelectionError(MODEL_GROUP_INVALID, "; ".join(errors), errors=errors)
