# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Opt-in UTC event timestamps for latency analysis."""

import logging
from datetime import datetime, timezone
from enum import Enum
from urllib.parse import quote

from jiuwenswarm.common.log_context import log_session_id
from jiuwenswarm.perf.config import get_perf_summary_config
from jiuwenswarm.perf.context import get_current_llm_call

logger = logging.getLogger("jiuwenswarm.server.timing")


def emit_timing(
    event: str, *, request_id: str | None = None, request=None, ctx=None, request_purpose=None, **fields: object,
) -> None:
    """Log existing measurements and identifiers without changing request state."""
    try:
        if not get_perf_summary_config().timing_logs_enabled or not logger.isEnabledFor(logging.INFO):
            return
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        request_id = request_id or getattr(request, "request_id", None)
        if not request_id or request_id == "?":
            from jiuwenswarm.perf.interface_hooks import resolve_stream_request_id

            request_id = resolve_stream_request_id()
            if not request_id:
                # Session startup can precede perf binding. Use the ID shown in the log prefix.
                try:
                    from openjiuwen.extensions.observability.span_context import get_current_request_id

                    request_id = get_current_request_id()
                except ImportError:
                    pass
        if event == "pre_llm":
            fields["session_id"] = fields.get("session_id") or log_session_id.get()
        if event in ("pre_llm", "llm_stream_start") and request_purpose in (None, "", "chat", "assistant"):
            # Model.stream stamps compaction only after pre_llm runs.
            try:
                from openjiuwen.core.context_engine.context.compression_scope import (
                    current_context_compression_operation_id,
                )

                if not current_context_compression_operation_id():
                    fields["llm_call_id"] = get_current_llm_call()[0]
            except ImportError:
                pass  # Older Core versions cannot reliably identify nested calls.
        if ctx is not None:
            fields["turn"] = getattr(getattr(ctx, "inputs", None), "react_iteration", None)
            fields["retry_attempt"] = getattr(ctx, "retry_attempt", None)
            if event == "llm_call_end":
                fields["context_usage_request_id"] = getattr(ctx, "context_usage_request_id", None)
        values = {"event": event, "request_id": request_id or "-", "timestamp": timestamp, **fields}
        message = " ".join(
            f"{key}={quote(str(value.value if isinstance(value, Enum) else value), safe=':./+-')}"
            for key, value in values.items() if value is not None and value != ""
        )
        logger.info("[TIMING-V2] %s", message)
    except Exception:
        # Observability must never interrupt the operation being measured.
        pass
