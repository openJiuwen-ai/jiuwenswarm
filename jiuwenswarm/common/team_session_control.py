# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session control switches for the chat input "+" menu in cluster (team) mode.

The master switch ``team_session_control_enabled`` gates every per-session team
option in the "+" menu. Each child switch exposes one option. The keys are
stored flat under ``experimental`` in config.yaml and mirrored as
``"true"``/``"false"`` text in the config panel payload.
"""

from __future__ import annotations

from typing import Any

TEAM_SESSION_CONTROL_ENABLED_KEY = "team_session_control_enabled"

# Master switch first, then child switches. Defaults apply when a key is absent.
TEAM_SESSION_CONTROL_DEFAULTS: dict[str, bool] = {
    TEAM_SESSION_CONTROL_ENABLED_KEY: False,
    "team_session_git_identity_enabled": False,
    "team_session_leader_harness_enabled": False,
    "team_session_hitt_enabled": True,
}


def flatten_team_session_control_for_config_panel(raw: dict[str, Any] | None) -> dict[str, str]:
    """Project the session control switches of a raw config into panel text values.

    Args:
        raw: Parsed config.yaml content; ``None`` or missing sections use defaults.

    Returns:
        Mapping from each switch key to ``"true"`` or ``"false"``.
    """
    experimental = (raw or {}).get("experimental") or {}
    if not isinstance(experimental, dict):
        experimental = {}
    payload: dict[str, str] = {}
    for key, default in TEAM_SESSION_CONTROL_DEFAULTS.items():
        payload[key] = "true" if _switch_enabled(experimental.get(key), default) else "false"
    return payload


def _switch_enabled(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "on"}
