# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Functional connection probe for the browser decision model (Jev / System One).

``config.validate_model`` dispatches here for the ``validate_decision``
operation. The probe sends one minimal typed System One request through the
same core client the browser policy uses and validates the answer structure, so
a passing probe proves the endpoint, credential, model name and wire protocol
all work together.

One implementation covers all three providers: ``openrouter`` speaks the same
protocol under ``/decisions`` (with ``typesafe/jev-*`` model names), while
``typesafe`` and ``custom`` use ``/systemone`` (``jev-*`` model names).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Mapping
from typing import Any

import httpx

from jiuwenswarm.common.browser_settings import JEV_PROVIDER_DEFAULTS, validate_jev_api_base
from jiuwenswarm.common.config import get_config, resolve_env_vars
from jiuwenswarm.common.model_error_messages import user_facing_model_error

logger = logging.getLogger(__name__)

OPERATION_DECISION = "validate_decision"
PROBE_OPERATIONS = frozenset({OPERATION_DECISION})
DECISION_PROBE_TIMEOUT_SECONDS = 20.0

_PROBE_CRITERIA = {"ok": "The word is OK", "other": "Anything else"}
_PROBE_QUESTION = {
    "type": "choice",
    "instructions": "Choose the option that matches the word OK.",
    "criteria": _PROBE_CRITERIA,
}

_OPENROUTER_MODEL_RE = re.compile(r"typesafe/jev-\d+\.\d+(?:\.\d+)?(?:-\d{8})?")


class DecisionProbeError(Exception):
    """A probe failure whose message is safe to show to the user."""

    def __init__(self, message: str, *, code: str = "LLM_ERROR") -> None:
        super().__init__(message)
        self.code = code


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _saved_decision_section() -> dict[str, Any]:
    try:
        config = get_config() or {}
    except Exception:  # noqa: BLE001 - a broken config surfaces as missing fields
        return {}
    browser = config.get("browser") if isinstance(config, dict) else None
    raw = browser.get("decision") if isinstance(browser, dict) else None
    return resolve_env_vars(raw) if isinstance(raw, dict) else {}


def resolve_decision_probe_connection(params: Mapping[str, Any]) -> dict[str, str]:
    """Resolve draft or saved decision-model connection fields.

    Draft fields override the saved ``browser.decision`` section. A blank
    ``api_key`` falls back to the provider's key environment variable, so the
    card-level probe sends no credential.
    """
    section = _saved_decision_section()
    saved_provider = _clean(section.get("provider"))
    provider = _clean(params.get("provider")) or saved_provider or "typesafe"
    if provider not in JEV_PROVIDER_DEFAULTS:
        raise DecisionProbeError(
            "provider must be one of: openrouter, typesafe, custom", code="BAD_REQUEST",
        )
    defaults = JEV_PROVIDER_DEFAULTS[provider]
    same_as_saved = provider == (saved_provider or "typesafe")
    model = _clean(params.get("model")) or (
        _clean(section.get("model")) if same_as_saved else ""
    ) or defaults["model"]
    api_base = _clean(params.get("api_base")) or (
        _clean(section.get("api_base")) if same_as_saved else ""
    ) or defaults["api_base"]
    api_key = _clean(params.get("api_key"))
    if not api_key:
        key_env = _clean(section.get("api_key_env")) if same_as_saved else ""
        key_env = key_env or defaults["api_key_env"]
        api_key = os.environ.get(key_env, "").strip()
    if not model or not api_base:
        raise DecisionProbeError(
            "model and api_base are required for the decision model", code="BAD_REQUEST",
        )
    try:
        api_base = validate_jev_api_base(api_base)
    except ValueError as exc:
        raise DecisionProbeError(str(exc), code="BAD_REQUEST") from None
    if not api_key:
        raise DecisionProbeError(
            "api_key is required for the decision model", code="BAD_REQUEST",
        )
    return {
        "provider": provider,
        "model": model,
        "api_base": api_base,
        "api_key": api_key,
        "endpoint_path": "/decisions" if provider == "openrouter" else "/systemone",
    }


def response_model_matches(provider: str, requested: str, resolved: Any) -> bool:
    """Mirror the browser policy's resolved-model check per provider."""
    if provider == "openrouter":
        if not isinstance(resolved, str) or not _OPENROUTER_MODEL_RE.fullmatch(resolved):
            return False
        if requested == "~typesafe/jev-latest" or resolved == requested:
            return True
        return not re.search(r"-\d{8}$", requested) and bool(
            re.fullmatch(re.escape(requested) + r"-\d{8}", resolved)
        )
    if not isinstance(resolved, str) or not resolved.startswith("jev-"):
        return False
    return requested in {"jev-latest", "jev-preview"} or resolved == requested


def _describe_probe_exception(exc: BaseException, api_key: str) -> str:
    from jiuwenswarm.common.config_panel.models_handlers import _redact_probe_error

    # The core client wraps transport failures in a FrameworkError carrying the
    # original exception; an unwrapped client raises it directly, so classify
    # the wrapped cause first and the exception itself last.
    cause = getattr(exc, "cause", None)
    if not isinstance(cause, BaseException):
        cause = exc.__cause__
    if not isinstance(cause, BaseException):
        cause = exc
    if isinstance(cause, httpx.HTTPStatusError):
        status = cause.response.status_code
        if status in (401, 403):
            return f"authentication failed (HTTP {status})"
        return f"the decision service returned HTTP {status}"
    if isinstance(cause, (TimeoutError, httpx.TimeoutException)):
        return "the decision service timed out"
    if isinstance(cause, httpx.HTTPError):
        return f"could not reach the decision service ({type(cause).__name__})"
    if isinstance(cause, (json.JSONDecodeError, ValueError)):
        return "the decision service returned an invalid response"
    message = user_facing_model_error(cause)
    return _redact_probe_error(message, api_key)


def _validate_probe_answer(response: Any) -> None:
    from openjiuwen.harness.tools.browser_move.decision.jev_client import validate_choice

    answers = getattr(response, "answers", None)
    answer = answers.get("probe") if isinstance(answers, Mapping) else None
    payload = answer.model_dump() if hasattr(answer, "model_dump") else answer
    try:
        validate_choice(payload, _PROBE_CRITERIA, 0.0)
    except Exception:  # noqa: BLE001 - any rejected structure is one safe diagnostic
        raise DecisionProbeError("the decision service returned an invalid choice answer") from None


async def probe_decision_connection(params: Mapping[str, Any]) -> None:
    """Send one minimal typed System One request and validate the answer."""
    connection = resolve_decision_probe_connection(params)
    from openjiuwen.core.foundation.llm.system_one import JevSystemOneClient

    client = JevSystemOneClient(
        api_key=connection["api_key"],
        api_base=connection["api_base"],
        model_name=connection["model"],
        endpoint_path=connection["endpoint_path"],
        timeout=DECISION_PROBE_TIMEOUT_SECONDS,
        max_retries=0,
    )
    try:
        async with asyncio.timeout(DECISION_PROBE_TIMEOUT_SECONDS + 5):
            response = await client.system_one(
                state="probe",
                questions={"probe": _PROBE_QUESTION},
                model=connection["model"],
            )
    except TimeoutError:
        raise DecisionProbeError("the decision service timed out") from None
    except DecisionProbeError:
        raise
    except Exception as exc:  # noqa: BLE001 - map every failure to a safe detail
        logger.info(
            "[config.validate_model] decision probe request failed: %s",
            type(exc).__name__,
        )
        raise DecisionProbeError(_describe_probe_exception(exc, connection["api_key"])) from None
    finally:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001 - closing failures must not mask the result
            pass
    model = getattr(response, "model", None)
    if not response_model_matches(connection["provider"], connection["model"], model):
        raise DecisionProbeError(
            f"the decision service returned model {model!r}, expected {connection['model']!r}",
        )
    _validate_probe_answer(response)


async def config_validate_decision_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: Any,
) -> None:
    """Run the decision model probe for ``config.validate_model``."""
    request_params = params if isinstance(params, Mapping) else {}
    try:
        await probe_decision_connection(request_params)
    except DecisionProbeError as exc:
        logger.info("[config.validate_model] %s probe failed: %s", OPERATION_DECISION, exc)
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code=exc.code)
        return
    except Exception:  # noqa: BLE001 - never leak internals to the caller
        logger.exception("[config.validate_model] %s probe failed unexpectedly", OPERATION_DECISION)
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="unexpected error while testing the connection; see the logs",
            code="INTERNAL_ERROR",
        )
        return
    await channel.send_response(
        ws, req_id, ok=True, payload={"ok": True, "operation": OPERATION_DECISION},
    )
