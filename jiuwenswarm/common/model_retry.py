# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared construction of the host's existing model anomaly rail."""

import logging
from typing import Any

from openjiuwen.harness.rails import ModelAnomalyDetectionRail

from jiuwenswarm.common.config import get_config


logger = logging.getLogger(__name__)


def resolve_ui_runtime_language(explicit: str | None = None) -> str:
    """Return harness ``cn`` / ``en`` for user-facing copy.

    Prefers an explicit UI language, then the current interface preference.
    """
    from jiuwenswarm.common.i18n import to_runtime_language

    mapped = to_runtime_language(explicit)
    if mapped is not None:
        return mapped
    try:
        from jiuwenswarm.enterprise.config.preferred_language import (
            configured_preferred_language,
        )

        mapped = to_runtime_language(configured_preferred_language())
        if mapped is not None:
            return mapped
    except Exception:  # noqa: BLE001
        logger.debug("resolve UI language for model anomaly rail failed", exc_info=True)
    return "en"


def build_model_anomaly_detection_rail(
    config_base: dict[str, Any] | None = None,
    ui_language: str | None = None,
) -> ModelAnomalyDetectionRail | None:
    """Build the configured rail for the main agent or a PCS request scope."""
    try:
        config_base = config_base or get_config()
        guard_cfg = config_base.get("execution_guard", {}) if isinstance(config_base, dict) else {}
        retry_cfg = (
            guard_cfg.get("model_anomaly_detection_rail", {})
            if isinstance(guard_cfg, dict)
            else {}
        )
        if retry_cfg.get("enabled", False) is not True:
            logger.info("[JiuWenSwarmDeepAdapter] ModelAnomalyDetectionRail disabled by config")
            return None
        rail = ModelAnomalyDetectionRail(
            max_retries=retry_cfg.get("max_retries", 2),
            repeat_min_pattern_chars=retry_cfg.get("repeat_min_pattern_chars", 2),
            repeat_max_pattern_chars=retry_cfg.get("repeat_max_pattern_chars", 64),
            repeat_min_count=retry_cfg.get("repeat_min_count", 6),
            repeat_min_total_chars=retry_cfg.get("repeat_min_total_chars", 160),
            repeat_window_chars=retry_cfg.get("repeat_window_chars", 1024),
            single_char_repeat_count=retry_cfg.get("single_char_repeat_count", 100),
            tool_loop_compact=retry_cfg.get("tool_loop_compact"),
            transient_max_retries=retry_cfg.get("transient_max_retries", 3),
        )
        set_ui_language = getattr(rail, "set_ui_language", None)
        if callable(set_ui_language):
            set_ui_language(resolve_ui_runtime_language(ui_language))
        logger.info("[JiuWenSwarmDeepAdapter] ModelAnomalyDetectionRail create success")
        return rail
    except Exception as exc:
        logger.warning("[JiuWenSwarmDeepAdapter] ModelAnomalyDetectionRail create failed: %s", exc)
        return None
