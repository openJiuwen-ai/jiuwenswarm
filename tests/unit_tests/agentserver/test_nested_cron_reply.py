# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the scheduled execution short-circuit."""

from contextlib import ExitStack, aclosing
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, ReqMethod
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


CRON_METADATA = {"cron": {"job_id": "job-1", "run_id": "run-1"}}
NESTED_REQUEST = "每五分钟创建喝水定时任务"


class ReachedChatExecution(Exception):
    """Stop at the normal chat path before any model setup."""


@pytest.fixture
def adapter(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._is_session_scoped_adapter = True
    adapter._instance = object()
    monkeypatch.setattr(adapter, "_ensure_enterprise_models", AsyncMock())
    monkeypatch.setattr(adapter, "_model_config_error", lambda request: None)
    monkeypatch.setattr(adapter, "_handle_slash_command", AsyncMock(return_value=None))
    monkeypatch.setattr(adapter, "_ensure_chat_extensions", AsyncMock(side_effect=ReachedChatExecution))
    return adapter


async def _run(adapter, query, *, mode="agent.work.normal", metadata=None):
    request = AgentRequest(
        request_id="test-request",
        session_id="test-session",
        channel_id="web",
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": mode, "query": query},
        metadata=metadata or {},
    )
    with ExitStack() as trace_scope:
        async with aclosing(adapter._run_message_stream(request, {}, trace_scope)) as stream:
            return [chunk async for chunk in stream]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "expected_reply"),
    [
        ("cn", "定时任务执行期间无法再创建定时任务。请在定时任务页面另建任务。"),
        ("en", "A scheduled task cannot create another scheduled task. Create it from the Scheduled Tasks page."),
    ],
)
async def test_nested_cron_returns_only_one_terminal_reply(adapter, monkeypatch, language, expected_reply):
    monkeypatch.setattr(adapter, "_resolve_user_facing_runtime_language", lambda: language)

    chunks = await _run(adapter, NESTED_REQUEST, metadata=CRON_METADATA)

    (reply,) = chunks
    assert reply.is_complete
    assert reply.payload == {"event_type": "chat.final", "content": expected_reply}
    adapter._ensure_chat_extensions.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "mode", "metadata"),
    [
        (NESTED_REQUEST, "agent.work.normal", {}),
        (NESTED_REQUEST, "agent.work.normal", {"cron_session": {"job_id": "job-1"}}),
        (NESTED_REQUEST, "agent.work.plan", CRON_METADATA),
        (NESTED_REQUEST, "agent.code.normal", CRON_METADATA),
        (f"{NESTED_REQUEST}，然后计算 27 + 15。", "agent.work.normal", CRON_METADATA),
    ],
)
async def test_nested_cron_guard_allows_normal_chat_execution(adapter, query, mode, metadata):
    with pytest.raises(ReachedChatExecution):
        await _run(adapter, query, mode=mode, metadata=metadata)
