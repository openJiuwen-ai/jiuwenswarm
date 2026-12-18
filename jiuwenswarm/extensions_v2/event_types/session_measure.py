# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Contract for read-only session measurement notifications."""

from typing import Literal, NotRequired, TypedDict

from openjiuwen.core.events import ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

SESSION_MEASURE_EVENT = "session.measure"
UsageUnit = Literal["context", "turns"]


class SessionMeasureInput(TypedDict):
    """Flat window readings and, on native notifications, the current request."""

    context_tokens: int | float | None
    context_window_tokens: int | float | None
    usage_percent: float | None
    turns: NotRequired[int]
    changed: tuple[UsageUnit, ...]
    session_id: NotRequired[str]
    request_id: NotRequired[str]
    input_tokens: NotRequired[int | float | None]
    output_tokens: NotRequired[int | float | None]
    total_tokens: NotRequired[int | float | None]
    cache_tokens: NotRequired[int | float | None]
    cache_hit_rate: NotRequired[str | None]
    model: NotRequired[str | None]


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
