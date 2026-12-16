# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stop SDK Team replay paths when the model provider rejects its API key."""

import logging
from collections.abc import Mapping
from functools import wraps
from typing import Any

from jiuwenswarm.common.model_error_messages import is_rejected_model_api_key

logger = logging.getLogger(__name__)


def install_model_auth_retry_guard() -> None:
    """Apply the same authentication rule to Team retry and round continuation."""
    try:
        from openjiuwen.agent_teams.agent import stream_controller
        from openjiuwen.agent_teams.harness import native_harness
    except ImportError:
        logger.warning("Team model authentication guard could not import the SDK hooks")
        return

    # The pinned SDK exposes these replay decisions only through private hooks.
    controller = getattr(stream_controller, "StreamController", None)
    harness = getattr(native_harness, "NativeHarness", None)
    handle_retry = getattr(controller, "_handle_retry", None)
    settle_round = getattr(harness, "_settle_round_done", None)
    detect_task_failed = getattr(stream_controller, "_detect_task_failed", None)
    if not (callable(handle_retry) and callable(settle_round) and callable(detect_task_failed)):
        logger.warning("Team model authentication guard could not find the SDK hooks")
        return
    if getattr(handle_retry, "_swarm_auth_guard", False) is True:
        return
    missing = object()

    @wraps(handle_retry)
    async def handle_retry_with_auth_guard(self: Any, chunk: Any) -> bool:
        try:
            failure = detect_task_failed(chunk)
            if isinstance(failure, tuple) and len(failure) == 2:
                error = failure[1]
                if isinstance(error, str) and is_rejected_model_api_key(error):
                    return False
        except Exception as exc:
            logger.warning("Team model authentication retry guard failed (%s)", type(exc).__name__)
        return await handle_retry(self, chunk)

    @wraps(settle_round)
    async def settle_round_with_auth_guard(self: Any, active: Any, cmd: Any) -> None:
        try:
            result = getattr(cmd, "result", None)
            error = result.get("error") if isinstance(result, Mapping) else None
            if (
                getattr(cmd, "error", missing) is None
                and isinstance(error, str)
                and is_rejected_model_api_key(error)
                and hasattr(active, "graceful_abort")
            ):
                # The SDK consumes this flag during settlement and creates a fresh ActiveRound for the next round.
                active.graceful_abort = True
        except Exception as exc:
            logger.warning("Team model authentication settlement guard failed (%s)", type(exc).__name__)
        await settle_round(self, active, cmd)

    handle_retry_with_auth_guard._swarm_auth_guard = True  # type: ignore[attr-defined]
    setattr(controller, "_handle_retry", handle_retry_with_auth_guard)
    setattr(harness, "_settle_round_done", settle_round_with_auth_guard)
