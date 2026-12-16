# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stop SDK Team replay paths when the model provider rejects its API key."""

from typing import Any

from openjiuwen.agent_teams.agent.stream_controller import StreamController, _detect_task_failed
from openjiuwen.agent_teams.harness.native_harness import NativeHarness

from jiuwenswarm.common.model_error_messages import is_rejected_model_api_key


def install_model_auth_retry_guard() -> None:
    """Apply the same authentication rule to Team retry and round continuation."""
    handle_retry = StreamController._handle_retry
    if getattr(handle_retry, "_swarm_auth_guard", False):
        return
    settle_round = NativeHarness._settle_round_done

    async def handle_retry_with_auth_guard(self: StreamController, chunk: Any) -> bool:
        failure = _detect_task_failed(chunk)
        if failure is not None and is_rejected_model_api_key(failure[1]):
            return False
        return await handle_retry(self, chunk)

    async def settle_round_with_auth_guard(self: NativeHarness, active: Any, cmd: Any) -> None:
        error = (cmd.result or {}).get("error")
        if cmd.error is None and isinstance(error, str) and is_rejected_model_api_key(error):
            # Use the SDK’s per-round stop path after the failure has been emitted.
            active.graceful_abort = True
        await settle_round(self, active, cmd)

    handle_retry_with_auth_guard._swarm_auth_guard = True  # type: ignore[attr-defined]
    StreamController._handle_retry = handle_retry_with_auth_guard  # type: ignore[method-assign]
    NativeHarness._settle_round_done = settle_round_with_auth_guard  # type: ignore[method-assign]
