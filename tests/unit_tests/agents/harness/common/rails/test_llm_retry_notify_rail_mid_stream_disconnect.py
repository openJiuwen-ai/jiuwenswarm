# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mid-stream peer-disconnect (``RemoteProtocolError``) retry behavior.

The MaaS gateway can close the HTTP chunked stream mid-response on long
thinking-heavy turns (httpx ``RemoteProtocolError: peer closed connection
without sending complete message body (incomplete chunked read)``). The parent
classifier's type/message markers do not cover that wording, so an 11-minute
run died as a terminal error without any retry (OA.05000010, 2026-12-16).
These tests pin the host-side additive classification: the fix must work even
against an installed openjiuwen whose marker lists are not yet updated.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ModelCallInputs

from jiuwenswarm.agents.harness.common.rails.llm_retry_notify_rail import (
    NotifyingLLMRetryRail,
    TeamMemberNotifyingLLMRetryRail,
)

PLATFORM_BASE = "https://modelgw-0008.officeace.cn-southwest-2.huaweicloud-agentarts.com/v2"

_OBSERVED_DISCONNECT = (
    "RemoteProtocolError: peer closed connection without sending complete message body "
    "(incomplete chunked read)"
)


class FrameworkError(Exception):
    pass


def _wrapper(message: str, cause: BaseException | None = None) -> FrameworkError:
    exc = FrameworkError(message)
    if cause is not None:
        exc.__cause__ = cause
    return exc


def _agent_core_wrapped_disconnect() -> FrameworkError:
    """Reproduce the exact wrapper the agent-core OpenAIModelClient raises."""
    return _wrapper(
        f"openAI API async stream error: {_OBSERVED_DISCONNECT}",
        httpx.RemoteProtocolError(
            "peer closed connection without sending complete message body (incomplete chunked read)"
        ),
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


@pytest.mark.parametrize(
    "exc",
    [
        # Bare httpx exception: type name + message wording both classify.
        httpx.RemoteProtocolError(
            "peer closed connection without sending complete message body (incomplete chunked read)"
        ),
        # agent-core wrapper: the wording rides in the wrapped message.
        _agent_core_wrapped_disconnect(),
        # Wording drift guard: either half of the observed text is enough.
        FrameworkError("async stream error: incomplete chunked read"),
    ],
)
def test_mid_stream_disconnect_is_transient(exc: BaseException) -> None:
    assert NotifyingLLMRetryRail._looks_like_transient_invoke(exc) is True


def test_cause_chain_disconnect_wording_classifies() -> None:
    """Regression (NT-12778-001): the host fallback must walk the cause chain.

    If a future agent-core wrapper moves the disconnect wording into
    ``__cause__`` while keeping a clean root message, the additive host-side
    path still has to classify the error as transient.
    """
    exc = _wrapper(
        "openAI API async stream error: connection dropped",
        httpx.RemoteProtocolError(
            "peer closed connection without sending complete message body (incomplete chunked read)"
        ),
    )
    assert NotifyingLLMRetryRail._looks_like_transient_invoke(exc) is True


def test_cause_chain_deterministic_error_stays_non_retryable() -> None:
    """Non-retryable precedence holds when the deterministic marker sits mid-chain."""
    exc = _wrapper(
        "openAI API async stream error: request rejected",
        httpx.RemoteProtocolError("peer closed connection after error code: 429"),
    )
    assert NotifyingLLMRetryRail._looks_like_transient_invoke(exc) is False


@pytest.mark.asyncio
async def test_mid_stream_disconnect_retries_as_transient_invoke() -> None:
    """Regression: the observed incident error must produce a retry request."""
    rail = _rail()
    ctx = _ctx(_agent_core_wrapped_disconnect())

    await rail.on_model_exception(ctx)

    request = ctx.consume_retry_request()
    assert request is not None
    assert request.delay_seconds == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_mid_stream_disconnect_exhaustion_emits_retry_exhausted_error() -> None:
    """After the budget is spent the terminal error frame is surfaced, not swallowed."""

    class _Session:
        def __init__(self) -> None:
            self.events: list[object] = []

        async def write_stream(self, schema: object) -> None:
            self.events.append(schema)

    session = _Session()
    rail = _rail(notify_user_on_retry=True, notify_user_on_exhausted=True)
    ctx = _ctx(_agent_core_wrapped_disconnect(), session=session)

    await rail.on_model_exception(ctx)
    ctx.consume_retry_request()
    await rail.on_model_exception(ctx)

    exhausted = [e for e in session.events if e.type == "error"]
    assert len(exhausted) == 1
    assert exhausted[0].payload.get("error_type") == "llm_retry_exhausted"
    assert "peer closed connection" in exhausted[0].payload.get("error", "")


@pytest.mark.asyncio
async def test_deterministic_errors_stay_non_retryable() -> None:
    """The added markers must not broaden retries to deterministic failures."""
    rail = _rail()

    bad_request = _wrapper(
        "openAI API async stream error: BadRequestError: Error code: 400 - max_tokens"
    )
    ctx = _ctx(bad_request)
    await rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is None

    rate_limited = _wrapper("peer closed connection after rate limit rejection: error code: 429")
    ctx = _ctx(rate_limited)
    await rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is None


@pytest.mark.asyncio
async def test_team_member_rail_inherits_mid_stream_disconnect_retry() -> None:
    rail = TeamMemberNotifyingLLMRetryRail(
        api_base=PLATFORM_BASE,
        notify_user_on_retry=False,
        notify_user_on_exhausted=False,
        max_retries=1,
        backoff_seconds=[0.0],
    )
    ctx = _ctx(_agent_core_wrapped_disconnect())

    await rail.on_model_exception(ctx)

    assert ctx.consume_retry_request() is not None
