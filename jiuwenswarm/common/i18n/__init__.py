# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AgentServer tool / interrupt copy internationalization."""

from jiuwenswarm.common.i18n.translate import (
    detect_query_language,
    normalize_preferred_language,
    resolved_runtime_language,
    strip_turn_protocol_blocks,
    t,
    to_runtime_language,
    try_normalize_preferred_language,
)

__all__ = (
    "detect_query_language",
    "normalize_preferred_language",
    "resolved_runtime_language",
    "strip_turn_protocol_blocks",
    "t",
    "to_runtime_language",
    "try_normalize_preferred_language",
)
