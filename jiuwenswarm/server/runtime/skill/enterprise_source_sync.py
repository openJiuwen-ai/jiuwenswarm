# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Load the current Agent's enterprise skill sources before plaza RPCs."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

SKILL_SOURCE_PLAZA_HANDLERS: frozenset[str] = frozenset(
    {
        "handle_skills_source_providers",
        "handle_skills_source_search",
        "handle_skills_source_install",
        "handle_skills_updates_check",
        "handle_skills_update",
    }
)


def source_entries_from_source_config(
    source_config: list[dict[str, Any]] | None,
    kind: str,
) -> list[dict[str, Any]] | None:
    """Return source entries for ``kind`` from first-class source_config rows.

    ``None`` means that kind is absent. Connector callers leave the registry
    unchanged. A list (including empty) means apply that kind from the slot.
    """
    if source_config is None:
        return None
    wanted = str(kind or "").strip().lower()
    kind_rows: list[dict[str, Any]] = []
    for row in source_config:
        if not isinstance(row, dict):
            continue
        if str(row.get("kind") or "").strip().lower() == wanted:
            kind_rows.append(row)
    if not kind_rows:
        return None
    entries: list[dict[str, Any]] = []
    for row in kind_rows:
        if not bool(row.get("enabled", True)):
            continue
        entry = row.get("source_entry")
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _source_config_slot_referenced(loaded: Any) -> bool:
    template_ref = getattr(loaded, "template_ref", None)
    if not isinstance(template_ref, dict):
        return False
    refs = template_ref.get("source_config")
    if not isinstance(refs, list):
        return False
    return any(str(item or "").strip() for item in refs)


def enterprise_skill_sources_to_apply(loaded: Any) -> list[dict[str, Any]] | None:
    """Return enterprise skill sources to apply onto the registry.

    ``None`` means the snapshot is incomplete, so the caller leaves the
    current registry unchanged. A list, including empty, is authoritative:
    a missing skill-source slot clears previously applied sources.
    """
    if loaded is None:
        return None
    source_config = getattr(loaded, "source_config", None)
    entries = source_entries_from_source_config(source_config, "skill")
    if entries is not None:
        return entries
    if source_config is not None:
        return []
    if _source_config_slot_referenced(loaded):
        return None
    return []


async def ensure_enterprise_skill_sources_for_request(
    skill_manager: Any,
    request: Any,
) -> None:
    """Apply the routed Agent's skill ``source_config`` onto ``skill_manager``.

    Personal edition keeps the process-start default registry. Load failures
    leave the current registry unchanged so a plaza miss does not wipe sources
    that a chat turn already applied. A loaded snapshot with no skill-source
    slot clears the registry.
    """
    from jiuwenswarm.common.edition import is_enterprise

    if not is_enterprise() or skill_manager is None:
        return

    try:
        from jiuwenswarm.enterprise.config.effective.loader import (
            load_effective_enterprise_config,
        )
        from jiuwenswarm.enterprise.config.effective.schemas import (
            DEFAULT_AGENT_LOAD_SLOTS,
        )

        loaded = await load_effective_enterprise_config(
            request, DEFAULT_AGENT_LOAD_SLOTS
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[skills] enterprise skill source load failed",
            exc_info=True,
        )
        return

    entries = enterprise_skill_sources_to_apply(loaded)
    if entries is None:
        return

    try:
        await skill_manager.apply_skill_source_configs(
            [{"custom_config": {"skill_sources": entries}}]
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[skills] enterprise skill source apply failed",
            exc_info=True,
        )
