# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Contract for read-only session measurement notifications."""

from typing import Literal, NotRequired, Required, TypedDict

from openjiuwen.core.events import ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

SESSION_MEASURE_EVENT = "session.measure"
UsageUnit = Literal["context", "turns"]


class SessionRequestUsage(TypedDict, total=False):
    """Window readings shared by both sources, plus optional native round details."""

    session_id: str
    request_id: str
    input_tokens: int | float | None
    output_tokens: int | float | None
    total_tokens: int | float | None
    cache_tokens: int | float | None
    cache_hit_rate: str | None
    context_window_tokens: Required[int | float | None]
    usage_percent: Required[float | None]
    model: str | None


class SessionMeasureContext(TypedDict, total=False):
    """Current occupancy, independent of the request's cumulative input tokens."""

    tokens: int | float


class SessionMeasureInput(SessionRequestUsage):
    """Host observations, with unavailable optional readings omitted."""

    context: SessionMeasureContext
    rateLimits: list[dict[str, object]]
    cost: NotRequired[dict[str, int | float]]
    turns: NotRequired[int]
    changed: list[UsageUnit]


class SessionMeasureResult(TypedDict):
    """Units changed since the previous observation of this session."""

    changed: list[UsageUnit]


class SessionMeasureError(RuntimeError):
    """The calling plugin has no active invocation or bound session."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"session measurement failed: {code}")


def register_session_measure_event(bus: ExtensionEventBus) -> None:
    from jiuwenswarm.extensions_v2.event_handlers.session_measure import session_measure_core

    bus.register_event_type(SESSION_MEASURE_EVENT, match_pattern_subset, session_measure_core)
