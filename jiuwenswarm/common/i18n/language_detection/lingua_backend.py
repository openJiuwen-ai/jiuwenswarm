# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Optional lingua-backed query language detector.

``lingua`` is not a hard dependency. This module is only constructed when the
package is installed (or explicitly requested); otherwise callers fall back to
the zero-dependency heuristic detector.
"""

from __future__ import annotations

import importlib
import logging
import os
import threading
from typing import Any

from .heuristic import clean_query_text, has_english_evidence

logger = logging.getLogger(__name__)

_MIN_RELATIVE_DISTANCE_ENV = "JIUWENSWARM_QUERY_LANGUAGE_MIN_RELATIVE_DISTANCE"
_DEFAULT_MIN_RELATIVE_DISTANCE = 0.05


def lingua_available() -> bool:
    """Return True when the optional ``lingua`` package can be imported."""
    try:
        importlib.import_module("lingua")
    except Exception:  # noqa: BLE001 - optional dependency absent/broken
        return False
    return True


def _min_relative_distance() -> float:
    raw = os.getenv(_MIN_RELATIVE_DISTANCE_ENV, "").strip()
    if not raw:
        return _DEFAULT_MIN_RELATIVE_DISTANCE
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            "invalid %s=%r; using default %.2f",
            _MIN_RELATIVE_DISTANCE_ENV,
            raw,
            _DEFAULT_MIN_RELATIVE_DISTANCE,
        )
        return _DEFAULT_MIN_RELATIVE_DISTANCE
    return min(max(value, 0.0), 1.0)


class LinguaQueryLanguageDetector:
    """Detect zh/en with ``lingua`` and abstain for everything else."""

    name = "lingua"

    def __init__(
        self,
        detector: Any = None,
        *,
        min_relative_distance: float | None = None,
    ) -> None:
        self._detector = detector
        self._min_relative_distance = (
            _min_relative_distance()
            if min_relative_distance is None
            else min(max(min_relative_distance, 0.0), 1.0)
        )
        self._lock = threading.Lock()

    def _ensure_detector(self) -> Any:
        if self._detector is not None:
            return self._detector
        with self._lock:
            if self._detector is None:
                from lingua import LanguageDetectorBuilder

                self._detector = (
                    LanguageDetectorBuilder.from_all_languages()
                    .with_minimum_relative_distance(self._min_relative_distance)
                    .build()
                )
        return self._detector

    def warmup(self) -> None:
        """Load language models once so the first request does not pay for it."""
        detector = self._ensure_detector()
        try:
            detector.detect_language_of("warmup")
        except Exception:  # noqa: BLE001 - warmup must never break startup
            logger.debug("lingua warmup probe failed", exc_info=True)

    def detect(self, text: object) -> str | None:
        if not isinstance(text, str):
            return None
        cleaned = clean_query_text(text)
        if not cleaned.strip():
            return None
        detector = self._ensure_detector()
        language = detector.detect_language_of(cleaned)
        if language is None:
            return None
        name = str(getattr(language, "name", language))
        if name == "CHINESE":
            return "zh"
        if name == "ENGLISH":
            return "en" if has_english_evidence(cleaned) else None
        # Japanese / Korean / other Latin-script languages: the product only
        # ships zh/en, so abstain instead of forcing a label.
        return None
