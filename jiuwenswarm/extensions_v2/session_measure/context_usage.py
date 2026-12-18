# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Capture adapter observations for the session.measure service."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping

from openjiuwen.core.events import SessionContext

from jiuwenswarm.extensions_v2.event_types.session_measure import SessionRequestUsage
from jiuwenswarm.server.runtime.session.model_selection_store import SESSION_MODEL_INFO_KEY, sanitize_model_info
from jiuwenswarm.server.runtime.session.session_statistics import SESSION_USAGE_INFO_KEY, build_usage_snapshot

logger = logging.getLogger(__name__)

TEAM_LEADER_MODEL_USAGE_FIELD = "_team_leader_model_usage"
MODEL_USAGE_COUNTERS = ("input_tokens", "output_tokens", "total_tokens", "cache_tokens")


def notify_context_usage(
    session_id: str,
    request_id: str,
    *,
    usage: dict,
    model: str | None = None,
    context_window_tokens: int | None = None,
    usage_percent: float | None = None,
    cwd: str | None = None,
    project_root: str | None = None,
    model_info: Mapping[str, object] | None = None,
    context_usage: dict | None = None,
    team_leader: bool = False,
) -> asyncio.Task | None:
    """Schedule usage with workspace facts captured at the host call boundary."""

    if not session_id:
        return None
    from jiuwenswarm.extensions_v2.assembly import get_measurement_service

    measurement = get_measurement_service()
    if measurement is None:
        return None
    from jiuwenswarm.server.runtime.session.history_context import bound_history_context

    try:
        bound = bound_history_context(session_id)
        bound_metadata = getattr(bound, "metadata", None)
        if bound_metadata is None:
            bound_metadata = {}
        if not isinstance(bound_metadata, Mapping):
            logger.debug("[ExtensionsV2] invalid usage identity metadata")
            return None
        metadata: dict[str, object] = {
            name: bound_metadata[name] for name in ("channel_id", "user_id")
            if name in bound_metadata
        }
    except Exception:  # noqa: BLE001 - failed observation must not break a completed round
        logger.debug("[ExtensionsV2] usage identity capture failed", exc_info=True)
        return None
    if project_root is not None:
        metadata["project_root"] = project_root
    if model_info is not None:
        metadata[SESSION_MODEL_INFO_KEY] = sanitize_model_info(model_info)
    # A zero input count does not carry a cache count in chat.usage_summary.
    turn_usage = {name: usage.get(name) for name in MODEL_USAGE_COUNTERS}
    input_tokens = turn_usage["input_tokens"]
    if not isinstance(input_tokens, (int, float)) or input_tokens <= 0:
        turn_usage.pop("cache_tokens")
    try:
        snapshot = build_usage_snapshot(
            session_id,
            context_usage=context_usage,
            turn_usage={
                "request_id": request_id, "timestamp": time.time(),
                "usage": turn_usage,
            },
            team_leader=team_leader,
        )
    except (TypeError, ValueError):
        logger.debug("[ExtensionsV2] invalid usage observation", exc_info=True)
        return None
    if snapshot is None or (team_leader and snapshot["context"] is None):
        return None
    metadata[SESSION_USAGE_INFO_KEY] = snapshot
    # Use only validated provider counters. The window can belong to a different model call.
    turn = snapshot["turn"] or {}
    inputs, cached = turn.get("input_tokens"), turn.get("cache_tokens")
    request = SessionRequestUsage(
        session_id=session_id, request_id=request_id, model=model,
        input_tokens=inputs, output_tokens=turn.get("output_tokens"), total_tokens=turn.get("total_tokens"),
        cache_tokens=cached, cache_hit_rate=f"{cached / inputs:.1%}" if inputs and cached is not None else None,
        context_window_tokens=context_window_tokens, usage_percent=usage_percent,
    )
    context = SessionContext(session_id=session_id, cwd=cwd, metadata=metadata)
    return measurement.publish(context, request=request)
