# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-level choice of the harness a team leader runs on.

The leader runs on the native DeepAgent (``"jiuwen"``) unless
``modes.team.<team>.leader.cli_agent`` names a third-party harness. A chat
session may override that per team build: the selection maps onto
``LeaderSpec.cli_agent`` before the spec is built, and core then decides how
the leader is hosted. The choice is fixed when the team is built; a running
leader is never moved to another harness.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

NATIVE_LEADER_HARNESS = "jiuwen"
"""The local DeepAgent leader (``LeaderSpec.cli_agent is None``)."""

LEADER_HARNESSES = (NATIVE_LEADER_HARNESS, "claude", "codex")
"""Selectable leader harnesses. Only SDK backends can drive a leader in core."""

DEFAULT_TEAM_KEY = "jiuwen_team"


def normalize_leader_harness(value: Any) -> str | None:
    """Return ``value`` as a known leader harness name.

    Args:
        value: Raw request or metadata value.

    Returns:
        One of ``LEADER_HARNESSES``, or ``None`` for an absent or unknown value.
    """
    name = str(value or "").strip().lower()
    return name if name in LEADER_HARNESSES else None


def leader_harness_from_cli_agent(cli_agent: Any) -> str:
    """Map a ``leader.cli_agent`` config value to a selectable harness name.

    Args:
        cli_agent: The configured ``leader.cli_agent``; blank means native.

    Returns:
        The harness name; an unsupported CLI kind is returned as-is so the
        caller can show what is configured.
    """
    name = str(cli_agent or "").strip().lower()
    return name or NATIVE_LEADER_HARNESS


def configured_leader_harness(raw: Mapping[str, Any], *, team_key: str = DEFAULT_TEAM_KEY) -> str:
    """Read the configured leader harness of one ``modes.team`` entry.

    Args:
        raw: The whole configuration mapping.
        team_key: Key under ``modes.team``.

    Returns:
        The harness name the configuration selects.
    """
    node: Any = raw
    for segment in ("modes", "team", team_key, "leader"):
        node = node.get(segment) if isinstance(node, Mapping) else None
    cli_agent = node.get("cli_agent") if isinstance(node, Mapping) else None
    return leader_harness_from_cli_agent(cli_agent)


def apply_leader_harness(spec: Any, harness: str) -> None:
    """Point the spec's leader at ``harness`` before the team is built.

    Core validates ``leader.cli_agent`` only when the spec model is built, so
    this re-checks the same rules here and fails with a message the user can
    act on instead of a build error later.

    Args:
        spec: A ``TeamAgentSpec`` that has not been built yet.
        harness: One of ``LEADER_HARNESSES``.

    Raises:
        ValueError: The harness is unknown, its kind is not declared in
            ``external_cli_agents``, its SDK is missing, or the leader has a
            goal, which a third-party leader does not support.
    """
    if normalize_leader_harness(harness) is None:
        raise ValueError(f"unknown leader harness {harness!r}; expected one of {list(LEADER_HARNESSES)}")
    if harness == NATIVE_LEADER_HARNESS:
        spec.leader.cli_agent = None
        return
    declared = {config.cli_agent for config in spec.external_cli_agents}
    if harness not in declared:
        raise ValueError(
            f"Leader harness {harness!r} is not enabled for this team; enable it under "
            f"external CLI agents (modes.team.<team>.external_cli_agents) first",
        )
    from openjiuwen.agent_teams.external.cli_agent.backends import missing_sdk_requirement

    missing = missing_sdk_requirement(harness)
    if missing is not None:
        raise ValueError(f"Leader harness {harness!r} needs the {missing.module!r} package, which is not installed")
    if spec.leader.goal is not None:
        raise ValueError(f"Leader harness {harness!r} does not support leader.goal; turn the leader goal off first")
    spec.leader.cli_agent = harness


__all__ = [
    "LEADER_HARNESSES",
    "NATIVE_LEADER_HARNESS",
    "apply_leader_harness",
    "configured_leader_harness",
    "leader_harness_from_cli_agent",
    "normalize_leader_harness",
]
