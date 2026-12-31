# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Agentic Hub environment settings, honouring the legacy ``TEAM_SKILLS_HUB_*`` names."""

from __future__ import annotations

import os
from collections.abc import Mapping

HUB_ENV_PREFIX = "AGENTIC_HUB_"
_LEGACY_HUB_ENV_PREFIX = "TEAM_SKILLS_HUB_"


def hub_env(name: str, default: str = "", *, environ: Mapping[str, str] | None = None) -> str:
    """Return an Agentic Hub setting, falling back to its legacy ``TEAM_SKILLS_HUB_*`` name.

    A non-empty ``AGENTIC_HUB_*`` value wins. Names outside that prefix are read as-is.

    Args:
        name: Environment variable name.
        default: Value returned when both names are unset or empty.
        environ: Environment to read; defaults to ``os.environ``.

    Returns:
        The effective value, or ``default``.
    """
    source = os.environ if environ is None else environ
    value = source.get(name) or ""
    if value or not name.startswith(HUB_ENV_PREFIX):
        return value or default
    legacy = source.get(_LEGACY_HUB_ENV_PREFIX + name[len(HUB_ENV_PREFIX):]) or ""
    return legacy or default


def hub_env_update(name: str, value: str) -> dict[str, str]:
    """Pair a cleared Agentic Hub setting with its legacy name.

    Reads fall back to the legacy name while the current one is empty, so clearing a
    setting must also blank a legacy value that would otherwise stay in effect.

    Args:
        name: Environment variable name being written.
        value: Value being written.

    Returns:
        The environment updates to persist.
    """
    if value or not name.startswith(HUB_ENV_PREFIX):
        return {name: value}
    legacy = _LEGACY_HUB_ENV_PREFIX + name[len(HUB_ENV_PREFIX):]
    return {name: value, legacy: ""} if os.environ.get(legacy) else {name: value}
