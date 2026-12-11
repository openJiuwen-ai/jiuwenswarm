# Copyright (c) 2026 Chrys. All rights reserved.

"""Bounded classification for the optional runtime-error diagnostic."""

from __future__ import annotations

import subprocess
from typing import Any

from jiuwenswarm.pact_core.runtime import RuntimeContractError, RuntimeStateError

RUNTIME_ERROR_CATEGORIES = frozenset({
    "pact_state",
    "pact_contract",
    "timeout",
    "os_error",
    "subprocess",
    "unknown",
})
_MAX_CATEGORY_LENGTH = 32


def classify_runtime_error(exc: BaseException) -> str:
    """Map a live exception to a fixed category without exposing its identity."""
    # Match the imported PACT classes, never names: a same-named unrelated
    # exception stays unknown. TimeoutError must precede its OSError base.
    if isinstance(exc, RuntimeStateError):
        return "pact_state"
    if isinstance(exc, RuntimeContractError):
        return "pact_contract"
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return "timeout"
    if isinstance(exc, OSError):
        return "os_error"
    if isinstance(exc, subprocess.SubprocessError):
        return "subprocess"
    return "unknown"


def sanitize_runtime_error_category(value: Any) -> str | None:
    """Return a fixed category only for an exact builtin string member."""
    if type(value) is not str or len(value) > _MAX_CATEGORY_LENGTH:
        return None
    return value if value in RUNTIME_ERROR_CATEGORIES else None
