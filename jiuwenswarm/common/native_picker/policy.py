# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web 路径选择器原生交互能力判定（可信启动前解析并冻结）。"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

NATIVE_PICKER_ALLOWED_ENV = "JIUWENSWARM_NATIVE_PICKER_ALLOWED"
_ALLOWED: bool | None = None


def _is_local_interactive_session(env: Mapping[str, str], platform: str) -> bool:
    # JIUWENSWARM_HEADLESS only hides launcher console windows (e.g. debug mode);
    # it is not evidence that the user desktop lacks a graphical session.
    if str(env.get("SSH_CONNECTION") or "").strip() or str(env.get("SSH_TTY") or "").strip():
        return False
    if platform == "linux" and not (
        str(env.get("DISPLAY") or "").strip()
        or str(env.get("WAYLAND_DISPLAY") or "").strip()
    ):
        return False
    return True


def resolve_native_picker_allowed(
    env: Mapping[str, str],
    *,
    platform: str | None = None,
    default_intent: bool = False,
) -> bool:
    """Resolve whether native dialogs are allowed; enterprise/AgentOS always deny."""
    plat = sys.platform if platform is None else platform
    if str(env.get("JIUWENSWARM_EDITION") or "").strip().lower() == "enterprise":
        return False
    if str(env.get("JIUWENSWARM_RUNTIME_PROFILE") or "").strip().lower() == "agentos":
        return False
    explicit = str(env.get(NATIVE_PICKER_ALLOWED_ENV) or "").strip().lower()
    if explicit in {"0", "false", "off", "no"}:
        return False
    requested = explicit in {"1", "true", "on", "yes"} or default_intent or (
        str(env.get("JIUWENSWARM_DESKTOP") or "").strip() == "1"
    )
    return requested and _is_local_interactive_session(env, plat)


def arm_native_picker(*, default_intent: bool = False) -> bool:
    """Freeze capability before dotenv and export the single inherited env value."""
    global _ALLOWED
    if _ALLOWED is None:
        _ALLOWED = resolve_native_picker_allowed(os.environ, default_intent=default_intent)
        os.environ[NATIVE_PICKER_ALLOWED_ENV] = "1" if _ALLOWED else "0"
    return _ALLOWED


def native_picker_allowed() -> bool:
    return arm_native_picker()
