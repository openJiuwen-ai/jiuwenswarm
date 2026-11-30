# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Structured timings routed through the existing AgentServer logging handlers."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from jiuwenswarm.perf.config import get_perf_summary_config

logger = logging.getLogger("jiuwenswarm.server.timing")
CallTimingKey = str | int | tuple[str, int, int, str]


@dataclass
class CallTiming:
    started_at: float
    fields: dict[str, str | int | float]
    ttft_ms: float | None = None
    stream_count: int = 0


def emit_timing(event: str, duration_ms: float, *, status: str, **fields: object) -> None:
    """Log allowlisted metadata supplied by the caller without affecting execution."""
    try:
        if get_perf_summary_config().timing_logs_enabled and logger.isEnabledFor(logging.INFO):
            duration_ms = round(max(0.0, duration_ms), 1)
            logger.info("%s duration_ms=%.1f status=%s", event, duration_ms, status, extra={
                "event": event,
                "duration_ms": duration_ms,
                "status": status,
                **{key: value for key, value in fields.items() if value is not None and value != ""},
            })
    except Exception:
        # Logging failures must not replace a return value, error, or cancellation.
        pass
