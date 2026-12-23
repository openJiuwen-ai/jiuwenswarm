# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cron turns reject ask_user the same way permission ask is fail-closed."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.harness.rails.interrupt.interrupt_base import InterruptResult, RejectResult

from jiuwenswarm.agents.harness.common.a4p.execution_context import (
    AUTHORIZATION_EXECUTION_CONTEXTS,
    AuthorizationExecutionContext,
    AuthorizerRoute,
)
from jiuwenswarm.agents.harness.common.rails.ask_user_rail import StructuredAskUserRail
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
    TOOL_PERMISSION_CHANNEL_ID,
    TOOL_PERMISSION_REQUEST_ID,
)


def _make_tool_call(arguments: dict | None = None) -> ToolCall:
    payload = arguments or {"query": "How should I continue?"}
    return ToolCall(
        id="tc_ask",
        type="function",
        name="ask_user",
        arguments=json.dumps(payload),
    )


def _ctx(session_id: str = "cron-session") -> SimpleNamespace:
    return SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: session_id))


def _activate(
    *,
    session_id: str = "cron-session",
    request_id: str = "cron-job-1:1",
    channel_id: str = "web",
    metadata: dict | None = None,
    authorizer_route: AuthorizerRoute | None = None,
) -> None:
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(
        AuthorizationExecutionContext(
            request_id=request_id,
            session_id=session_id,
            channel_id=channel_id,
            agent_id="agent-1",
            metadata=metadata if metadata is not None else {"cron": {"job_id": "job-1"}},
            authorizer_route=authorizer_route,
        )
    )


@pytest.fixture(autouse=True)
def _clear_cron_context():
    AUTHORIZATION_EXECUTION_CONTEXTS.clear()
    channel_token = TOOL_PERMISSION_CHANNEL_ID.set("")
    request_token = TOOL_PERMISSION_REQUEST_ID.set("")
    yield
    AUTHORIZATION_EXECUTION_CONTEXTS.clear()
    TOOL_PERMISSION_CHANNEL_ID.reset(channel_token)
    TOOL_PERMISSION_REQUEST_ID.reset(request_token)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["web", "__cron__"])
async def test_cron_turn_rejects_ask_user_without_interrupt(channel_id: str) -> None:
    _activate(channel_id=channel_id)
    rail = StructuredAskUserRail()

    decision = await rail.resolve_interrupt(_ctx(), _make_tool_call(), None)

    assert isinstance(decision, RejectResult)
    assert "[CRON_INTERACTION_UNAVAILABLE]" in decision.tool_result
    assert "do not call ask_user again" in decision.tool_result


@pytest.mark.asyncio
async def test_cron_request_id_rejects_ask_user_without_metadata() -> None:
    TOOL_PERMISSION_REQUEST_ID.set("cron-job-1:1797678300")
    rail = StructuredAskUserRail()

    decision = await rail.resolve_interrupt(_ctx(), _make_tool_call(), None)

    assert isinstance(decision, RejectResult)
    assert "[CRON_INTERACTION_UNAVAILABLE]" in decision.tool_result


@pytest.mark.asyncio
async def test_cron_channel_contextvar_rejects_ask_user() -> None:
    TOOL_PERMISSION_CHANNEL_ID.set("__cron__")
    rail = StructuredAskUserRail()

    decision = await rail.resolve_interrupt(_ctx(), _make_tool_call(), None)

    assert isinstance(decision, RejectResult)
    assert "[CRON_INTERACTION_UNAVAILABLE]" in decision.tool_result


@pytest.mark.asyncio
async def test_ordinary_web_turn_still_interrupts_ask_user() -> None:
    _activate(
        request_id="web-request",
        channel_id="web",
        metadata={},
        authorizer_route=AuthorizerRoute(
            session_id="cron-session",
            app_id="default",
            agent_ref_mode="agent",
            agent_ref_id="default",
        ),
    )
    rail = StructuredAskUserRail()

    decision = await rail.resolve_interrupt(_ctx(), _make_tool_call(), None)

    assert isinstance(decision, InterruptResult)


@pytest.mark.asyncio
async def test_ordinary_follow_up_after_cron_still_interrupts_ask_user() -> None:
    _activate(channel_id="web")
    AUTHORIZATION_EXECUTION_CONTEXTS.clear()
    _activate(
        request_id="web-follow-up",
        channel_id="web",
        metadata={},
        authorizer_route=AuthorizerRoute(
            session_id="cron-session",
            app_id="default",
            agent_ref_mode="agent",
            agent_ref_id="default",
        ),
    )
    rail = StructuredAskUserRail()

    decision = await rail.resolve_interrupt(_ctx(), _make_tool_call(), None)

    assert isinstance(decision, InterruptResult)


@pytest.mark.asyncio
async def test_cron_turn_rejects_resume_instead_of_accepting_answer() -> None:
    _activate(channel_id="web")
    rail = StructuredAskUserRail()

    decision = await rail.resolve_interrupt(_ctx(), _make_tool_call(), "continue anyway")

    assert isinstance(decision, RejectResult)
    assert "[CRON_INTERACTION_UNAVAILABLE]" in decision.tool_result
