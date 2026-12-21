# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""给外接记忆插件提供受限的事件和子 span 操作。"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from contextlib import suppress
from itertools import islice
from threading import Lock
from types import TracebackType
from typing import Self

from openjiuwen.core.memory.external.recorder import (
    NoopSpanHandle,
    RecorderAttributes,
    SpanHandle,
)
from openjiuwen.extensions.observability.request_context import current_request
from openjiuwen.extensions.observability.setup import get_tracer
from openjiuwen.extensions.observability.span_context import MEMORY_TRACER_NAME
from opentelemetry import trace

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,95}")
_MAX_EVENTS = 64
_MAX_FIELDS = 16
_PRIVATE = frozenset(
    [
        "session_id",
        "request_id",
        "mode",
        "query",
        "records",
        "password",
        "secret",
        "token",
        "authorization",
        "api_key",
        "credentials",
        "content",
        "body",
        "exception",
    ]
)
# 只接受计数、耗时、标记和有限状态。自由文本可能包含记忆正文或凭据。
_STATES = frozenset(
    [
        "returned",
        "ok",
        "success",
        "empty",
        "skipped",
        "error",
        "failed",
        "timeout",
        "cancelled",
        "pending",
        "accepted",
        "rejected",
    ]
)
_RESERVED = ("openjiuwen.", "session.", "trace.", "span.", "request.", "otel.")


def _fields(attributes: RecorderAttributes | None) -> dict:
    if attributes is None:
        return {}
    if not isinstance(attributes, Mapping):
        raise TypeError("invalid memory attributes")
    fields = {}
    for key, value in islice(attributes.items(), _MAX_FIELDS):
        if (
            not isinstance(key, str)
            or not _NAME.fullmatch(key)
            or key.startswith(_RESERVED)
        ):
            continue
        if _PRIVATE.intersection(key.lower().split(".")):
            continue
        scalar = (
            type(value) is bool
            or (type(value) is int and -(2**63) <= value < 2**63)
            or (type(value) is float and math.isfinite(value))
        )
        state = (
            type(value) is str
            and key.rsplit(".", 1)[-1] in ("status", "outcome")
            and value in _STATES
        )
        if scalar or state:
            fields[key] = value
    return fields


def _event(span: trace.Span, name: str, attributes: RecorderAttributes | None) -> None:
    # SDK 的事件缓冲区满后会挤掉最早的事件，给框架的后续记录留出空间。
    with suppress(Exception):
        if (
            span.is_recording()
            and _NAME.fullmatch(name)
            and len(getattr(span, "events", ())) < _MAX_EVENTS
        ):
            span.add_event(name, _fields(attributes))


class TraceSpanHandle:
    """手动创建只开始计时，进入 with 才临时激活子 span。"""

    def __init__(self, span: trace.Span) -> None:
        self._span = span
        self._scope = None
        self._lock = Lock()
        self._ended = False

    def add_event(
        self, name: str, attributes: RecorderAttributes | None = None
    ) -> None:
        if not self._ended:
            _event(self._span, name, attributes)

    def end(self, attributes: RecorderAttributes | None = None) -> None:
        with self._lock:
            if self._ended:
                return
            self._ended = True
        with suppress(Exception):
            if attributes:
                self._span.set_attributes(_fields(attributes))
        with suppress(Exception):
            self._span.end()

    def __enter__(self) -> Self:
        if not self._ended and self._scope is None:
            with suppress(Exception):
                scope = trace.use_span(
                    self._span,
                    end_on_exit=False,
                    record_exception=False,
                    set_status_on_exception=False,
                )
                scope.__enter__()
                self._scope = scope
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._scope is not None:
            scope, self._scope = self._scope, None
            with suppress(Exception):
                scope.__exit__(None, None, None)
        if exc_type is not None and not self._ended:
            with suppress(Exception):
                self._span.set_status(trace.StatusCode.ERROR)
        self.end()


class TraceRecorder:
    """可跨请求复用。仅在调用时解析本轮请求和当前操作。"""

    def start_span(
        self, name: str, attributes: RecorderAttributes | None = None
    ) -> SpanHandle:
        with suppress(Exception):
            request = current_request()
            if (
                request is None
                or not request.root_context.is_valid
                or not _NAME.fullmatch(name)
            ):
                return NoopSpanHandle()
            parent = trace.get_current_span()
            context = parent.get_span_context()
            if not context.is_valid:
                parent = trace.NonRecordingSpan(request.root_context)
            elif (
                not parent.is_recording()
                or context.trace_id != request.root_context.trace_id
            ):
                return NoopSpanHandle()
            span = get_tracer(MEMORY_TRACER_NAME).start_span(
                name,
                context=trace.set_span_in_context(parent),
                attributes={**_fields(attributes), **request.attributes()},
            )
            if span.is_recording():
                return TraceSpanHandle(span)
        return NoopSpanHandle()

    def add_event(
        self, name: str, attributes: RecorderAttributes | None = None
    ) -> None:
        with suppress(Exception):
            request = current_request()
            span = trace.get_current_span()
            if request is None or not request.root_context.is_valid:
                return
            context = span.get_span_context()
            if (
                context.trace_id == request.root_context.trace_id
                and context != request.root_context
            ):
                _event(span, name, attributes)
