# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared helpers for ``rail.register`` profile normalization and gating."""

from __future__ import annotations

from typing import Any

from agent_gateway.common.mode_matrix import (
    NEW_TEAM_CODE_NORMAL,
    NEW_TEAM_CODE_PLAN,
    NEW_TEAM_DESIGN,
    TEAM_PLAN_CODE_MODE,
    is_team_mode,
)

from jiuwenswarm.common.eval_mode import is_eval_mode

_TEAM_CODE_MODES: frozenset[str] = frozenset(
    {
        "code.team",
        TEAM_PLAN_CODE_MODE,
        NEW_TEAM_CODE_NORMAL,
        NEW_TEAM_CODE_PLAN,
    }
)


def resolve_rail_profile(mode: str, *, is_code_agent: bool = False) -> str:
    """Map fine-grained runtime mode strings to a normalized ``rail.register`` profile.

    Returns one of ``"work" | "code" | "team" | "team_code" | "design"``.
    """
    normalized = str(mode or "").strip()
    if normalized == NEW_TEAM_DESIGN or normalized.startswith("team.design"):
        return "design"
    if normalized in _TEAM_CODE_MODES:
        return "team_code"
    if normalized and is_team_mode(normalized):
        return "team"
    if is_code_agent or normalized in ("code", "code.normal", "code.plan") or normalized.startswith("agent.code"):
        return "code"
    return "work"


def build_rail_registration_meta(
    mode: str,
    *,
    role: str = "",
    is_code_agent: bool = False,
) -> dict[str, str]:
    """Build the ``rail_registration_meta`` mapping carried by DeepAgent/Spec."""
    raw_mode = str(mode or "").strip() or ("code" if is_code_agent else "work")
    return {
        "profile": resolve_rail_profile(raw_mode, is_code_agent=is_code_agent),
        "mode": raw_mode,
        "role": str(role or "").strip(),
    }


def resolve_rail_registration_bus(*, eval_mode: bool | None = None) -> Any:
    """Return the active ``ExtensionEventBus`` when ``rail.register`` is enabled, else ``None``."""
    effective_eval = is_eval_mode() if eval_mode is None else bool(eval_mode)
    if effective_eval:
        return None
    try:
        from openjiuwen.core.runner import Runner

        from jiuwenswarm.agents.swarm.registry import supports_rail_registration_event

        if not supports_rail_registration_event():
            return None
        return Runner.get_extension_bus()
    except (AttributeError, ImportError, RuntimeError, TypeError, ValueError):
        return None


__all__ = [
    "build_rail_registration_meta",
    "resolve_rail_profile",
    "resolve_rail_registration_bus",
]
