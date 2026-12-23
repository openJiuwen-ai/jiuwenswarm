# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Validate the window declarations shared by packages and published descriptors."""

import re

_ROLE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
_SIZES = {"width", "height", "minWidth", "minHeight"}
_FIELDS = _SIZES | {"frame", "controls"}
_CONTROLS = {"close", "quit", "minimize", "toggleMaximize", "toggleFullscreen"}


def _valid_size(value: object) -> bool:
    """Match the integral JSON numbers that Electron accepts for window dimensions."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 320 <= value <= 4096
        and value == int(value)
    )


def valid_entry_windows(value: object) -> bool:
    """Require a complete window profile for each declared entry role."""
    if not isinstance(value, dict) or not value:
        return False
    for role, profile in value.items():
        if (not isinstance(role, str) or role == "workspace" or not _ROLE.fullmatch(role)
                or not isinstance(profile, dict) or profile.keys() != _FIELDS
                or any(not _valid_size(profile[field]) for field in _SIZES)
                or profile["minWidth"] > profile["width"] or profile["minHeight"] > profile["height"]):
            return False
        controls = profile["controls"]
        if (type(profile["frame"]) is not bool or not isinstance(controls, list)
                or not all(isinstance(action, str) and action in _CONTROLS for action in controls)
                or len(set(controls)) != len(controls)):
            return False
    return True
