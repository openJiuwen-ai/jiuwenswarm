# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Query language detection with an optional lingua backend.

Public contract: ``detect_query_language(text) -> "zh" | "en" | None``.
``None`` means "unknown / abstain"; callers fall back to the preference chain.

Provider selection (``JIUWENSWARM_QUERY_LANGUAGE_DETECTOR``):

- ``auto`` (default): lingua when importable, otherwise heuristic;
- ``heuristic``: force the zero-dependency detector;
- ``lingua``: request lingua, falling back to heuristic when unavailable.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Protocol

from .heuristic import (
    HeuristicQueryLanguageDetector,
    clean_query_text,
    has_english_evidence,
)
from .lingua_backend import LinguaQueryLanguageDetector, lingua_available

logger = logging.getLogger(__name__)

_PROVIDER_ENV = "JIUWENSWARM_QUERY_LANGUAGE_DETECTOR"
_PROVIDER_AUTO = "auto"
_PROVIDER_HEURISTIC = "heuristic"
_PROVIDER_LINGUA = "lingua"
_VALID_PROVIDERS = frozenset(
    {_PROVIDER_AUTO, _PROVIDER_HEURISTIC, _PROVIDER_LINGUA}
)


class QueryLanguageDetector(Protocol):
    """Minimal detector interface shared by both backends."""

    name: str

    def detect(self, text: object) -> str | None: ...

    def warmup(self) -> None: ...


_DETECTOR: QueryLanguageDetector | None = None
_DETECTOR_LOCK = threading.Lock()
_HEURISTIC_FALLBACK = HeuristicQueryLanguageDetector()


def _provider_choice() -> str:
    raw = os.getenv(_PROVIDER_ENV, _PROVIDER_AUTO)
    choice = (raw or "").strip().lower()
    return choice if choice in _VALID_PROVIDERS else _PROVIDER_AUTO


def _build_detector() -> QueryLanguageDetector:
    choice = _provider_choice()
    if choice == _PROVIDER_HEURISTIC:
        return HeuristicQueryLanguageDetector()
    if choice == _PROVIDER_LINGUA:
        if lingua_available():
            return LinguaQueryLanguageDetector()
        logger.warning(
            "%s=lingua requested but lingua is not installed; using heuristic",
            _PROVIDER_ENV,
        )
        return HeuristicQueryLanguageDetector()
    if lingua_available():
        return LinguaQueryLanguageDetector()
    return HeuristicQueryLanguageDetector()


def get_query_language_detector() -> QueryLanguageDetector:
    global _DETECTOR
    detector = _DETECTOR
    if detector is not None:
        return detector
    with _DETECTOR_LOCK:
        if _DETECTOR is None:
            _DETECTOR = _build_detector()
            logger.info("query language detector: %s", _DETECTOR.name)
        return _DETECTOR


def detect_query_language(text: object) -> str | None:
    """Detect the dominant language of a user turn: ``zh`` / ``en`` / None."""
    detector = get_query_language_detector()
    try:
        return detector.detect(text)
    except Exception:  # noqa: BLE001 - detection must never break a request
        logger.warning(
            "query language detection failed; falling back to heuristic",
            exc_info=True,
        )
        if detector is _HEURISTIC_FALLBACK:
            return None
        try:
            return _HEURISTIC_FALLBACK.detect(text)
        except Exception:  # noqa: BLE001
            logger.warning(
                "heuristic query language fallback failed; treating as unknown",
                exc_info=True,
            )
            return None


def warmup_query_language_detector() -> None:
    """Load the selected backend eagerly (safe to call at startup)."""
    try:
        get_query_language_detector().warmup()
    except Exception:  # noqa: BLE001 - warmup is best effort
        logger.warning("query language detector warmup failed", exc_info=True)


def query_language_detector_name() -> str:
    return get_query_language_detector().name


def reset_query_language_detector_for_tests() -> None:
    """Clear the cached detector (unit tests only)."""
    global _DETECTOR
    with _DETECTOR_LOCK:
        _DETECTOR = None


__all__ = (
    "HeuristicQueryLanguageDetector",
    "LinguaQueryLanguageDetector",
    "QueryLanguageDetector",
    "clean_query_text",
    "detect_query_language",
    "get_query_language_detector",
    "has_english_evidence",
    "lingua_available",
    "query_language_detector_name",
    "reset_query_language_detector_for_tests",
    "warmup_query_language_detector",
)
