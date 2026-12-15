# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""将 ``EffectiveEnterpriseConfig.recommendation`` 模板行写入 config 快照。

有启用模板时，用 ``topic_enabled`` / ``prompt_enabled`` / ``model`` 覆盖
``config.recommendation`` 对应字段，并剔除 ``model_config``（企业路径不写密钥快照）。
没有启用模板时 fail closed：``topic_enabled=false``、``prompt_enabled=false``、
``model=""``，并移除 ``model_config``，不回落 yaml 残留开启态。
"""

from __future__ import annotations

import copy
import logging
from typing import Any

logger = logging.getLogger(__name__)


def resolve_recommendation_config_row(enterprise: Any | None) -> dict[str, Any] | None:
    """取出 recommendation 单值槽位的唯一模板行。

    管理面 ``template_ref.recommendation`` 至多一条引用；加载侧也会截断多余 id。
    若快照仍出现多行（脏数据/单测直注入），只认第 0 行；该行 ``enabled=False``
    则视为无模板（不往后扫描）。
    """
    entities = (
        getattr(enterprise, "recommendation", None) if enterprise is not None else None
    )
    if not entities:
        return None
    if isinstance(entities, (list, tuple)) and len(entities) > 1:
        logger.warning(
            "[enterprise_recommendation_config] single-value recommendation slot "
            "has multiple templates, only the first one takes effect: ids=%s",
            [
                entity.get("template_id")
                for entity in entities
                if isinstance(entity, dict)
            ],
        )
    entity = entities[0] if isinstance(entities, (list, tuple)) else entities
    if not isinstance(entity, dict) or entity.get("enabled") is False:
        return None
    return dict(entity)


def _coerce_bool(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return default


def _normalize_model(raw: Any) -> str:
    if raw is None:
        return ""
    return str(raw).strip()


def _ensure_recommendation_section(merged: dict[str, Any]) -> dict[str, Any]:
    existing = merged.get("recommendation")
    rec_cfg = dict(existing) if isinstance(existing, dict) else {}
    merged["recommendation"] = rec_cfg
    return rec_cfg


def _apply_fail_closed(rec_cfg: dict[str, Any]) -> None:
    rec_cfg["topic_enabled"] = False
    rec_cfg["prompt_enabled"] = False
    rec_cfg["model"] = ""
    rec_cfg.pop("model_config", None)


def apply_enterprise_recommendation_config_to_config(
    config_base: dict[str, Any],
    enterprise: Any | None,
) -> tuple[dict[str, Any], bool]:
    """深拷贝 ``config_base`` 并按 recommendation 模板覆盖 ``recommendation`` 段。

    Returns:
        ``(merged, applied)``：企业路径总会写入开关（有行或 fail closed）。
    """
    merged = copy.deepcopy(config_base)
    rec_cfg = _ensure_recommendation_section(merged)
    row = resolve_recommendation_config_row(enterprise)

    if row is None:
        _apply_fail_closed(rec_cfg)
        logger.info(
            "[enterprise_recommendation_config] fail-closed: no enabled "
            "recommendation template, topic_enabled=false prompt_enabled=false"
        )
        return merged, True

    rec_cfg["topic_enabled"] = _coerce_bool(row.get("topic_enabled"), False)
    rec_cfg["prompt_enabled"] = _coerce_bool(row.get("prompt_enabled"), False)
    rec_cfg["model"] = _normalize_model(row.get("model"))
    rec_cfg.pop("model_config", None)

    logger.info(
        "[enterprise_recommendation_config] applied template_id=%s "
        "topic_enabled=%s prompt_enabled=%s model=%r",
        row.get("template_id"),
        rec_cfg.get("topic_enabled"),
        rec_cfg.get("prompt_enabled"),
        rec_cfg.get("model"),
    )
    return merged, True


__all__ = (
    "apply_enterprise_recommendation_config_to_config",
    "resolve_recommendation_config_row",
)