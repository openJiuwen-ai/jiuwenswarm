# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AgentServer tool / interrupt copy internationalization."""

from jiuwenswarm.common.i18n.language_detection import (
    query_language_detector_name,
    warmup_query_language_detector,
)
from jiuwenswarm.common.i18n.translate import (
    detect_query_language,
    normalize_preferred_language,
    t,
    to_runtime_language,
    try_normalize_preferred_language,
)

__all__ = (
    "detect_query_language",
    "normalize_preferred_language",
    "query_language_detector_name",
    "t",
    "to_runtime_language",
    "try_normalize_preferred_language",
    "warmup_query_language_detector",
)
