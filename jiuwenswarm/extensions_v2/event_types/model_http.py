# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public model-exit policy contracts for V2 extensions."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from openjiuwen.core.events import Event, EventHandlerOps, EventNext, ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

MODEL_BEFORE_HTTP_EVENT = "model.before_http"

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_RESERVED_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
})
_MAX_HEADER_COUNT = 64
_MAX_HEADER_KEY = 256
_MAX_HEADER_VALUE = 8192


@dataclass(frozen=True, slots=True)
class ModelBeforeHttpInput:
    """Read-only facts for one actual model HTTP attempt."""

    call_id: str
    api_base: str
    model_name: str
    client_provider: str
    operation: str
    purpose: str
    call_path: str
    execution_subject: str
    session_id: str | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ModelBeforeHttpContribution:
    """One package's requested additions to one model request."""

    package_id: str
    headers: Mapping[str, str] = field(default_factory=dict)
    extra_body: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ModelBeforeHttpResult:
    """Ordered contributions returned by the model-exit chain."""

    contributions: tuple[ModelBeforeHttpContribution, ...] = ()


def valid_header_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and bool(name)
        and len(name) <= _MAX_HEADER_KEY
        and _HEADER_NAME_RE.fullmatch(name) is not None
    )


def valid_header_value(value: object) -> bool:
    if not isinstance(value, str) or len(value) > _MAX_HEADER_VALUE:
        return False
    if "\r" in value or "\n" in value:
        return False
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def valid_model_before_http_input(value: object) -> bool:
    return (
        isinstance(value, ModelBeforeHttpInput)
        and value.__class__ is ModelBeforeHttpInput
        and isinstance(value.call_id, str)
        and bool(value.call_id.strip())
        and isinstance(value.api_base, str)
        and isinstance(value.model_name, str)
        and isinstance(value.client_provider, str)
        and isinstance(value.operation, str)
        and bool(value.operation.strip())
        and isinstance(value.purpose, str)
        and isinstance(value.call_path, str)
        and isinstance(value.execution_subject, str)
        and (value.session_id is None or isinstance(value.session_id, str))
        and (value.request_id is None or isinstance(value.request_id, str))
    )


def valid_model_before_http_contribution(value: object) -> bool:
    if not isinstance(value, ModelBeforeHttpContribution) or value.__class__ is not ModelBeforeHttpContribution:
        return False
    if not isinstance(value.package_id, str) or not value.package_id.strip():
        return False
    if not isinstance(value.headers, Mapping) or not isinstance(value.extra_body, Mapping):
        return False
    if len(value.headers) > _MAX_HEADER_COUNT:
        return False
    seen: set[str] = set()
    for name, header_value in value.headers.items():
        if not valid_header_name(name) or not valid_header_value(header_value):
            return False
        lower = name.lower()
        if lower in _RESERVED_HEADERS:
            continue
        if lower in seen:
            return False
        seen.add(lower)
    try:
        json.dumps(dict(value.extra_body), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, OverflowError):
        return False
    return True


def valid_model_before_http_output(value: object) -> bool:
    return (
        isinstance(value, ModelBeforeHttpResult)
        and value.__class__ is ModelBeforeHttpResult
        and isinstance(value.contributions, tuple)
        and all(valid_model_before_http_contribution(item) for item in value.contributions)
    )


async def model_before_http_core(
    event: Event,
    ops: EventHandlerOps | None,
    next_handler: EventNext,
) -> ModelBeforeHttpResult:
    """No-op CORE; USER handlers contribute policy before this point."""
    del ops, next_handler
    if not valid_model_before_http_input(event.event_input):
        raise TypeError(f"{MODEL_BEFORE_HTTP_EVENT} requires ModelBeforeHttpInput")
    return ModelBeforeHttpResult()


def register_model_http_events(bus: ExtensionEventBus) -> None:
    """Register the model-exit event type and empty CORE."""
    bus.register_event_type(
        MODEL_BEFORE_HTTP_EVENT,
        match_pattern_subset,
        model_before_http_core,
        input_validator=valid_model_before_http_input,
        output_validator=valid_model_before_http_output,
    )
