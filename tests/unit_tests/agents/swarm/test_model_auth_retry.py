# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the Team SDK's rejected-key replay guard."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.agent_teams.agent.stream_controller import StreamController
from openjiuwen.agent_teams.harness.native_harness import NativeHarness
from openjiuwen.agent_teams.harness.state import HarnessState

from jiuwenswarm.agents.swarm import model_auth_retry

RETRY = "_handle_retry"
SETTLE = "_settle_round_done"
REJECTED_KEY = "[181001] Error code: 401 - Incorrect API key provided"
TRANSIENT_ERROR = "[181001] Error code: 503 - Service unavailable"


@pytest.fixture
def reset_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_auth_retry, "_INSTALLED", False)
    monkeypatch.setattr(StreamController, RETRY, getattr(StreamController, RETRY))
    monkeypatch.setattr(NativeHarness, SETTLE, getattr(NativeHarness, SETTLE))


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "retries"), [(REJECTED_KEY, False), (TRANSIENT_ERROR, True)])
async def test_stream_retries_only_transient_error(reset_guard: None, error: str, retries: bool) -> None:
    send = AsyncMock()
    controller = SimpleNamespace(
        _resources=SimpleNamespace(harness=SimpleNamespace(send=send)),
        _retry_attempt=0,
        _emit_retry_output=AsyncMock(),
    )
    chunk = SimpleNamespace(payload=SimpleNamespace(type="task_failed", data=[SimpleNamespace(text=error)]))

    model_auth_retry.install_model_auth_retry_guard()

    assert await getattr(StreamController, RETRY)(controller, chunk=chunk) is retries
    assert send.await_count == int(retries)


@pytest.mark.asyncio
async def test_rejected_key_round_reports_failure_and_goes_idle(reset_guard: None) -> None:
    result = {"error": REJECTED_KEY}
    active = SimpleNamespace(graceful_abort=False, original_query="hello", pause_requested=False)
    cmd = SimpleNamespace(error=None, round_id=1, result=result)
    session = object()
    harness = SimpleNamespace(
        _session=session,
        _st=SimpleNamespace(active=active),
        loop_coordinator=Mock(),
        load_state=Mock(return_value=SimpleNamespace()),
        save_state=Mock(),
        _emit_round=AsyncMock(),
        _transition=AsyncMock(),
        _drain_follow_ups_discard=Mock(),
        _start_round=Mock(),
    )

    model_auth_retry.install_model_auth_retry_guard()

    await getattr(NativeHarness, SETTLE)(harness, active, cmd=cmd)
    harness._emit_round.assert_awaited_once_with("failed", 1, result)
    harness._transition.assert_awaited_once_with(HarnessState.IDLE)
    harness._drain_follow_ups_discard.assert_called_once_with(session)
    harness._start_round.assert_not_called()


@pytest.mark.asyncio
async def test_guard_preserves_sdk_arguments_and_metadata(
    reset_guard: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def retry(self: object, chunk: object, budget: int, *, timeout: int) -> bool:
        return budget == 2 and timeout == 5

    async def settle(self: object, active: SimpleNamespace, *, cmd: SimpleNamespace, attempt: int) -> None:
        active.received = (cmd, attempt)

    monkeypatch.setattr(StreamController, RETRY, retry)
    monkeypatch.setattr(NativeHarness, SETTLE, settle)
    model_auth_retry.install_model_auth_retry_guard()
    retry_wrapper = getattr(StreamController, RETRY)
    settle_wrapper = getattr(NativeHarness, SETTLE)
    model_auth_retry.install_model_auth_retry_guard()

    assert getattr(StreamController, RETRY) is retry_wrapper
    assert getattr(NativeHarness, SETTLE) is settle_wrapper
    assert retry_wrapper.__wrapped__ is retry
    assert settle_wrapper.__wrapped__ is settle
    assert await retry_wrapper(object(), object(), 2, timeout=5) is True
    active = SimpleNamespace(graceful_abort=False)
    cmd = SimpleNamespace(error=None, result={"error": TRANSIENT_ERROR})
    await settle_wrapper(object(), active=active, cmd=cmd, attempt=3)
    assert active.received == (cmd, 3)
    assert active.graceful_abort is False


def test_missing_sdk_settle_hook_leaves_retry_unmodified(
    reset_guard: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_retry = getattr(StreamController, RETRY)
    monkeypatch.delattr(NativeHarness, SETTLE)

    model_auth_retry.install_model_auth_retry_guard()

    assert getattr(StreamController, RETRY) is original_retry
