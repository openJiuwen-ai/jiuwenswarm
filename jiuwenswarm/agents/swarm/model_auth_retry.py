# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stop SDK Team replay paths when the model provider rejects its API key."""

from functools import wraps
from typing import Any

from openjiuwen.core.common.logging import team_logger

from jiuwenswarm.common.model_error_messages import is_rejected_model_api_key

_INSTALLED = False


def install_model_auth_retry_guard() -> None:
    """Apply the same authentication rule to Team retry and round continuation."""
    global _INSTALLED
    if _INSTALLED:
        return

    try:
        from openjiuwen.agent_teams.agent import stream_controller
        from openjiuwen.agent_teams.harness.native_harness import NativeHarness
    except ImportError as exc:
        team_logger.warning("[TeamModelAuthRetry] SDK imports unavailable: %s", exc)
        return

    # The pinned SDK has no public hooks for these two replay decisions.
    retry_hook = "_handle_retry"
    settle_hook = "_settle_round_done"
    controller = getattr(stream_controller, "StreamController", None)
    handle_retry = getattr(controller, retry_hook, None)
    settle_round = getattr(NativeHarness, settle_hook, None)
    detect_task_failed = getattr(stream_controller, "_detect_task_failed", None)
    if not (callable(handle_retry) and callable(settle_round) and callable(detect_task_failed)):
        team_logger.warning("[TeamModelAuthRetry] SDK replay hooks unavailable")
        return

    @wraps(handle_retry)
    async def handle_retry_with_auth_guard(self: Any, *args: Any, **kwargs: Any) -> bool:
        chunk = args[0] if args else kwargs.get("chunk")
        failure = detect_task_failed(chunk)
        if failure is not None and is_rejected_model_api_key(failure[1]):
            return False
        return await handle_retry(self, *args, **kwargs)

    @wraps(settle_round)
    async def settle_round_with_auth_guard(self: NativeHarness, *args: Any, **kwargs: Any) -> None:
        active = args[0] if args else kwargs.get("active")
        cmd = args[1] if len(args) > 1 else kwargs.get("cmd")
        if active is not None and cmd is not None and cmd.error is None:
            error = (cmd.result or {}).get("error")
            if isinstance(error, str) and is_rejected_model_api_key(error):
                # Let the SDK emit the failure and settle through its per-round stop path.
                active.graceful_abort = True
        await settle_round(self, *args, **kwargs)

    setattr(controller, retry_hook, handle_retry_with_auth_guard)
    setattr(NativeHarness, settle_hook, settle_round_with_auth_guard)
    _INSTALLED = True
    team_logger.info("[TeamModelAuthRetry] SDK replay guard installed")
