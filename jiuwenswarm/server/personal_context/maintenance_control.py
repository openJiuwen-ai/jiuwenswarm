# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Host-owned options and opportunistic wake-up for PCS knowledge maintenance."""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Awaitable, Callable
from typing import Any

FIELDS = frozenset({"maintenance_enabled", "maintenance_max_directories", "maintenance_max_documents"})
DEFAULT_DIRECTORIES = 5
DEFAULT_DOCUMENTS = 50
_BOUNDS = {"maintenance_max_directories": 50, "maintenance_max_documents": 500}
_IDLE_CHECK_SECONDS = 60
_LOG = logging.getLogger(__name__)


def bind_host(core: object) -> Any | None:
    """Return the complete optional Host capability from the installed Core, if available."""
    factory = getattr(core, "knowledge_maintenance_for_host", None)
    if not callable(factory):
        return None
    try:
        binding = factory()
    except Exception as exc:
        # A broken optional capability must not break ordinary config or collection requests.
        _LOG.warning("PersonalContext maintenance binding unavailable (%s)", type(exc).__name__)
        return None
    operations = ("set_access", "automatic_due", "status", "start", "stop")
    return binding if all(callable(getattr(binding, name, None)) for name in operations) else None


def public_status(status: dict) -> dict:
    """Keep internal validator messages and sandbox paths out of display text."""
    view = copy.deepcopy(status)
    rules = (
        ("capacity", ("capacity",)),
        ("sources", ("source attribution", "maintenance sources")),
        ("meaning", ("semantic review", "original statement", "statement witness")),
        ("length", ("length exception", "long selected page")),
        ("scope", ("selected batch", "scope", "upgraded", "level entry", "descendant", "selected review")),
        ("checklist", ("reviewed", "skipped", "result must", "maintenance result")),
    )
    records = [view.get(key) for key in ("running", "local", "manual")]
    records.extend(view.get("history") or [])
    for record in records:
        for batch in (record or {}).get("batches", []):
            if batch.get("issues"):
                codes = []
                for issue in batch["issues"]:
                    text = str(issue).casefold()
                    code = next((code for code, terms in rules if any(term in text for term in terms)), "integrity")
                    if code not in codes:
                        codes.append(code)
                batch["issues"] = codes
    return view


def options(config: dict[str, object], *, profile: object) -> dict[str, bool | int]:
    values = {
        "maintenance_enabled": config.get("maintenance_enabled", profile == "agent"),
        "maintenance_max_directories": config.get("maintenance_max_directories", DEFAULT_DIRECTORIES),
        "maintenance_max_documents": config.get("maintenance_max_documents", DEFAULT_DOCUMENTS),
    }
    if not isinstance(values["maintenance_enabled"], bool):
        raise ValueError("maintenance_enabled must be a boolean")
    for field, bound in _BOUNDS.items():
        value = values.get(field)
        if type(value) is not int or not 1 <= value <= bound:
            raise ValueError(f"{field} is out of range")
    return values


async def supervise(
    *,
    is_enabled: Callable[[], bool],
    wake: asyncio.Event,
    check_for_work: Callable[[], Awaitable[None]],
) -> None:
    """Check for optional work at startup and after a wake-up or idle interval."""
    while is_enabled():
        wake.clear()
        try:
            await check_for_work()
        except Exception as exc:
            # Optional work must never hold up the host or the next tick.
            _LOG.warning("PersonalContext auto maintenance could not check for work (%s)", type(exc).__name__)
        try:
            await asyncio.wait_for(wake.wait(), timeout=_IDLE_CHECK_SECONDS)
        except asyncio.TimeoutError:
            continue
