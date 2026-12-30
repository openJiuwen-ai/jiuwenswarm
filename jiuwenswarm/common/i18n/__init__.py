# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AgentServer tool / interrupt copy internationalization."""

from jiuwenswarm.common.i18n.translate import (
    detect_query_language,
    instruction_span_for_detection,
    normalize_preferred_language,
    register_runtime_language_provider,
    register_turn_language_provider,
    register_ui_language_provider,
    resolved_runtime_language,
    resolved_turn_language,
    resolved_ui_language,
    strip_turn_protocol_blocks,
    t,
    to_runtime_language,
    try_normalize_preferred_language,
)

__all__ = (
    "detect_query_language",
    "instruction_span_for_detection",
    "normalize_preferred_language",
    "register_runtime_language_provider",
    "register_turn_language_provider",
    "register_ui_language_provider",
    "resolved_runtime_language",
    "resolved_turn_language",
    "resolved_ui_language",
    "strip_turn_protocol_blocks",
    "t",
    "to_runtime_language",
    "try_normalize_preferred_language",
)
