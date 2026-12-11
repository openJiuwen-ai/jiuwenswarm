# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Classify bounded retries without retaining provider payloads or headers."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import random
import ssl
from typing import Any, Iterator


def exception_chain(error: BaseException) -> Iterator[BaseException]:
    """Visit a bounded cause chain while respecting suppressed contexts."""
    seen = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen and len(seen) < 16:
        seen.add(id(current))
        yield current
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)


def _get(value: Any, key: str, default: Any = None) -> Any:
    try:
        return value.get(key, default) if isinstance(value, Mapping) else getattr(value, key, default)
    except Exception:
        return default


def retry_status(error: BaseException) -> int | None:
    """Return the deepest available HTTP status, never provider text."""
    status = None
    for node in exception_chain(error):
        candidate = _get(node, "status_code", _get(_get(node, "response"), "status_code"))
        if isinstance(candidate, int) and not isinstance(candidate, bool) and 100 <= candidate <= 599:
            status = candidate
    return status


def reference_stream_timeout(error: BaseException) -> BaseException | None:
    """Read only the reference watchdog's typed, validated timeout signal."""
    from openjiuwen.core.foundation.llm import ReferenceStreamTimeoutError

    for node in exception_chain(error):
        if not isinstance(node, ReferenceStreamTimeoutError):
            continue
        if node.kind in {"first_output", "idle"} and node.source == "reference_watchdog":
            return node
    return None


def retry_reason(
    error: BaseException, *, jev: bool, reference: bool = False,
    provider_error_code: str | None = None, response_complete_seen: bool = False,
) -> str | None:
    """Retry only approved HTTP statuses or JEV transport failures."""
    nodes = tuple(exception_chain(error))
    if reference and response_complete_seen:
        return None
    for node in nodes:
        try:
            certificate_message = "certificate verify failed" in str(node).lower()
        except Exception:
            certificate_message = False
        if isinstance(node, ssl.SSLCertVerificationError) or certificate_message:
            return None
    status = retry_status(error)
    observed_codes = {provider_error_code} if provider_error_code is not None else set()
    if reference:
        from openjiuwen.core.foundation.llm import IncompleteReferenceStreamError

        if any(isinstance(node, ValueError) or type(node).__name__ in {
            "ProxyError", "APIResponseValidationError", "ValidationError", "JSONDecodeError",
        } for node in nodes):
            return None
        if any(isinstance(node, IncompleteReferenceStreamError) and not node.retryable for node in nodes):
            return None
        for node in nodes:
            node_status = _get(node, "status_code", _get(_get(node, "response"), "status_code"))
            valid_status_type = isinstance(node_status, int) and not isinstance(node_status, bool)
            if valid_status_type and node_status in {400, 401, 403, 404, 407, 422}:
                return None
            body = _get(node, "body")
            for value in (_get(body, "type"), _get(_get(body, "error"), "type")):
                if isinstance(value, str):
                    observed_codes.add(value)
        if observed_codes & {"authentication_error", "permission_error", "invalid_request_error"}:
            return None
    if status is not None:
        if status in {400, 401, 403, 404, 407, 422}:
            return None
        retryable_statuses = {429}
        if jev or reference:
            retryable_statuses.add(529)
        if reference:
            retryable_statuses.update({502, 503})
        if status in retryable_statuses:
            return "http_" + str(status)
    if reference and "overloaded_error" in observed_codes:
        return "provider_stream_overloaded"
    if reference and "rate_limit_error" in observed_codes:
        return "provider_stream_rate_limit"
    if status is not None:
        return None
    if any(type(node).__name__ == "ProxyError" for node in nodes):
        return None
    if jev and any(type(node).__name__ in {
        "APIConnectionError", "ConnectionError", "ConnectError", "ReadError", "WriteError",
        "RemoteProtocolError", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout",
    } for node in nodes):
        return "transport_error"
    if reference:
        from openjiuwen.core.foundation.llm import IncompleteReferenceStreamError

        timer = reference_stream_timeout(error)
        if timer is not None:
            return "reference_" + _get(timer, "kind") + "_timeout"
        if any(isinstance(node, IncompleteReferenceStreamError) and node.retryable for node in nodes):
            return "incomplete_reference_stream"
        if any(type(node).__name__ in {
            "APIConnectionError", "APITimeoutError", "ConnectError", "ReadError", "WriteError",
            "RemoteProtocolError", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout",
        } or isinstance(node, ConnectionError) for node in nodes):
            return "reference_transport_error"
    return None


def _nonnegative(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) and parsed >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _header(headers: Any, name: str) -> Any:
    try:
        return next((value for key, value in headers.items() if str(key).lower() == name.lower()), None)
    except Exception:
        return None


def retry_delay(error: BaseException, attempt: int) -> tuple[float, str]:
    """Honor safe retry hints; otherwise use 1s/2s plus at most 250ms jitter."""
    headers = None
    for node in exception_chain(error):
        candidate = _get(_get(node, "response"), "headers")
        if candidate is not None:
            headers = candidate
    milliseconds = _nonnegative(_header(headers, "retry-after-ms"))
    if milliseconds is not None:
        return milliseconds / 1000, "retry_after_ms"
    value = _header(headers, "Retry-After")
    seconds = _nonnegative(value)
    if seconds is not None:
        return seconds, "retry_after"
    if isinstance(value, str):
        try:
            date = parsedate_to_datetime(value)
            date = date.replace(tzinfo=timezone.utc) if date.tzinfo is None else date
            return max(0.0, (date - datetime.now(timezone.utc)).total_seconds()), "retry_after_date"
        except (TypeError, ValueError, OverflowError):
            pass
    return float(2 ** (attempt - 1)) + random.uniform(0.0, 0.25), "backoff_jitter"
