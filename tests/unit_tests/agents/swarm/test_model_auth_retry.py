# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the Team SDK's rejected-key replay guard."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.agent_teams.agent import stream_controller
from openjiuwen.agent_teams.agent.stream_controller import StreamController
from openjiuwen.agent_teams.harness.native_harness import NativeHarness
from openjiuwen.agent_teams.harness.state import HarnessState

from jiuwenswarm.agents.swarm.model_auth_retry import install_model_auth_retry_guard

REJECTED_KEY = "[181001] Error code: 401 - Incorrect API key provided"
UNAVAILABLE = "[181001] Error code: 503 - Service unavailable"
GATEWAY_ERROR = "[181001] Error code: 401 - APIG.1009: Invalid API key"


@pytest.fixture
def restore_sdk_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(StreamController, "_handle_retry", StreamController._handle_retry)
    monkeypatch.setattr(NativeHarness, "_settle_round_done", NativeHarness._settle_round_done)


@pytest.mark.parametrize(
    ("error", "retries"),
    [(REJECTED_KEY, False), (UNAVAILABLE, True), (GATEWAY_ERROR, True)],
)
@pytest.mark.asyncio
async def test_retry_stops_only_for_rejected_keys(restore_sdk_hooks: None, error: str, retries: bool) -> None:
    send = AsyncMock()
    controller = SimpleNamespace(
        _resources=SimpleNamespace(harness=SimpleNamespace(send=send)),
        _retry_attempt=0,
        _emit_retry_output=AsyncMock(),
    )
    chunk = SimpleNamespace(payload=SimpleNamespace(type="task_failed", data=[SimpleNamespace(text=error)]))

    install_model_auth_retry_guard()
    retry = StreamController._handle_retry
    settle = NativeHarness._settle_round_done
    install_model_auth_retry_guard()

    assert StreamController._handle_retry is retry
    assert NativeHarness._settle_round_done is settle
    assert await retry(controller, chunk) is retries
    assert send.await_count == int(retries)


@pytest.mark.asyncio
async def test_rejected_key_settles_without_starting_another_round(restore_sdk_hooks: None) -> None:
    result = {"error": f" [Retry 1/10] {REJECTED_KEY}"}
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

    install_model_auth_retry_guard()

    await NativeHarness._settle_round_done(harness, active, cmd)

    assert harness._st.active is None
    harness._emit_round.assert_awaited_once_with("failed", 1, result)
    harness._transition.assert_awaited_once_with(HarnessState.IDLE)
    harness._drain_follow_ups_discard.assert_called_once_with(session)
    harness._start_round.assert_not_called()


@pytest.mark.parametrize(
    "cmd",
    [
        SimpleNamespace(error=None, result="unexpected result"),
        SimpleNamespace(result={"error": REJECTED_KEY}),
        SimpleNamespace(error=None, result={"error": UNAVAILABLE}),
        SimpleNamespace(error=RuntimeError(), result={"error": REJECTED_KEY}),
    ],
)
@pytest.mark.asyncio
async def test_guard_preserves_sdk_settlement(monkeypatch: pytest.MonkeyPatch, cmd: object) -> None:
    settle = AsyncMock()
    monkeypatch.setattr(NativeHarness, "_settle_round_done", settle)
    monkeypatch.setattr(StreamController, "_handle_retry", AsyncMock())
    active = SimpleNamespace(graceful_abort=False)

    install_model_auth_retry_guard()
    await NativeHarness._settle_round_done(None, active, cmd)

    settle.assert_awaited_once_with(None, active, cmd)
    assert active.graceful_abort is False


@pytest.mark.asyncio
async def test_guard_leaves_unrecognized_detection_to_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    retry = AsyncMock(return_value=True)
    monkeypatch.setattr(StreamController, "_handle_retry", retry)
    monkeypatch.setattr(NativeHarness, "_settle_round_done", AsyncMock())
    monkeypatch.setattr(
        stream_controller, "_detect_task_failed", Mock(side_effect=[(181001, {}), RuntimeError()]),
    )
    chunk = object()

    install_model_auth_retry_guard()

    assert await StreamController._handle_retry(None, chunk) is True
    assert await StreamController._handle_retry(None, chunk) is True
    assert retry.await_count == 2
    retry.assert_awaited_with(None, chunk)


def test_missing_settle_hook_leaves_retry_unmodified(monkeypatch: pytest.MonkeyPatch) -> None:
    original_retry = StreamController._handle_retry
    monkeypatch.delattr(NativeHarness, "_settle_round_done")

    install_model_auth_retry_guard()

    assert StreamController._handle_retry is original_retry
