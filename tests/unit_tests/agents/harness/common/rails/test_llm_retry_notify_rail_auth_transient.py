# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Platform MaaS 401 (``auth_transient``) retry behavior.

The platform gateway can reject a still-valid AppKey for a short window right
after a new plan is activated (same client, same key, succeeds again minutes
later). Only that case is retried: third-party 401s stay deterministic and 403
still requires re-login instead of retry.
"""

from __future__ import annotations

from typing import Any

import pytest
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ModelCallInputs

from jiuwenswarm.agents.harness.common.rails.llm_retry_notify_rail import (
    NotifyingLLMRetryRail,
)

PLATFORM_BASE = "https://modelgw-0008.officeace.cn-southwest-2.huaweicloud-agentarts.com/v2"
THIRD_PARTY_BASE = "https://api.openai.com/v1"


class AuthenticationError(Exception):
    status_code = 401


class PermissionDeniedError(Exception):
    status_code = 403


class FrameworkError(Exception):
    pass


def _wrapper(message: str, cause: BaseException | None = None) -> FrameworkError:
    exc = FrameworkError(message)
    if cause is not None:
        exc.__cause__ = cause
    return exc


def _platform_auth_401() -> FrameworkError:
    return _wrapper(
        "openAI API async stream error: AuthenticationError: Error code: 401",
        AuthenticationError("Error code: 401"),
    )


def _ctx(exc: BaseException, *, session: Any = None) -> AgentCallbackContext:
    return AgentCallbackContext(
        agent=None,
        inputs=ModelCallInputs(messages=[], tools=None, model_context=None),
        context=None,
        session=session,
        extra={},
        exception=exc,
    )


def _rail(**kwargs: Any) -> NotifyingLLMRetryRail:
    params: dict[str, Any] = {
        "api_base": PLATFORM_BASE,
        "notify_user_on_retry": False,
        "notify_user_on_exhausted": True,
        "max_retries": 1,
        "backoff_seconds": [0.0],
    }
    params.update(kwargs)
    return NotifyingLLMRetryRail(**params)


@pytest.mark.asyncio
async def test_platform_401_retries_twice_with_independent_5s_10s_backoff() -> None:
    """Generic budget is 1, but auth_transient keeps its own 2-attempt budget."""
    rail = _rail(max_retries=1)
    ctx = _ctx(_platform_auth_401())

    await rail.on_model_exception(ctx)
    first = ctx.consume_retry_request()
    assert first is not None
    assert first.delay_seconds == pytest.approx(5.0)

    await rail.on_model_exception(ctx)
    second = ctx.consume_retry_request()
    assert second is not None
    assert second.delay_seconds == pytest.approx(10.0)

    await rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is None


@pytest.mark.asyncio
async def test_platform_401_matches_through_exception_cause_chain() -> None:
    """agent-core wraps the SDK error; the cause chain must still identify 401."""
    exc = _wrapper("model call failed", AuthenticationError("Error code: 401"))
    rail = _rail()
    ctx = _ctx(exc)

    await rail.on_model_exception(ctx)
    request = ctx.consume_retry_request()
    assert request is not None
    assert request.delay_seconds == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_platform_401_uses_api_base_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """OfficeClaw sidecar exports API_BASE; the rail resolves it when api_base is empty."""
    monkeypatch.setenv("API_BASE", PLATFORM_BASE)
    rail = _rail(api_base="")
    ctx = _ctx(_platform_auth_401())

    await rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is not None


@pytest.mark.asyncio
async def test_third_party_401_is_not_retried() -> None:
    rail = _rail(api_base=THIRD_PARTY_BASE)
    ctx = _ctx(_platform_auth_401())

    await rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is None


@pytest.mark.asyncio
async def test_platform_403_is_not_retried() -> None:
    exc = _wrapper(
        "openAI API async stream error: PermissionDeniedError: Error code: 403",
        PermissionDeniedError("Error code: 403"),
    )
    rail = _rail()
    ctx = _ctx(exc)

    await rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is None


@pytest.mark.asyncio
async def test_auth_transient_budget_does_not_consume_generic_retry_budget() -> None:
    rail = _rail(max_retries=0)
    auth_ctx = _ctx(_platform_auth_401())
    await rail.on_model_exception(auth_ctx)
    assert auth_ctx.consume_retry_request() is not None

    repeat_ctx = _ctx(Exception("LLM repeated stream output detected: field=content, unit='ab'"))
    await rail.on_model_exception(repeat_ctx)
    assert repeat_ctx.consume_retry_request() is None


@pytest.mark.asyncio
async def test_auth_transient_resets_after_successful_model_call() -> None:
    rail = _rail()
    ctx = _ctx(_platform_auth_401())
    await rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is not None

    ctx.exception = None
    await rail.after_model_call(ctx)

    ctx.exception = _platform_auth_401()
    await rail.on_model_exception(ctx)
    request = ctx.consume_retry_request()
    assert request is not None
    assert request.delay_seconds == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_auth_transient_exhaustion_does_not_emit_generic_exhausted_error() -> None:
    """Terminal copy belongs to relay-claw (OA.05002008), not to a generic error frame."""

    class _Session:
        def __init__(self) -> None:
            self.events: list[object] = []

        async def write_stream(self, schema: object) -> None:
            self.events.append(schema)

    session = _Session()
    rail = _rail(notify_user_on_retry=True, notify_user_on_exhausted=True)
    ctx = _ctx(_platform_auth_401(), session=session)

    for _ in range(3):
        await rail.on_model_exception(ctx)
        ctx.consume_retry_request()

    types = [event.type for event in session.events]
    assert types == ["retry_notification", "retry_notification"]
    assert not any(
        event.type == "error" and event.payload.get("error_type") == "llm_retry_exhausted"
        for event in session.events
    )
