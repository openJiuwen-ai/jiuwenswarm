# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Helpers for launching Python children from Windows virtual environments."""

from __future__ import annotations

from collections.abc import MutableMapping, Sequence
import os
from pathlib import Path
import sys

HEADLESS_PROCESS_ENV_VAR = "JIUWENSWARM_HEADLESS"


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def resolve_python_command(
    command: Sequence[str],
    env: MutableMapping[str, str],
    *,
    windows: bool | None = None,
    executable: str | None = None,
    base_executable: str | None = None,
) -> list[str]:
    """Resolve a Windows venv launcher to the real interpreter executable.

    uv-managed Windows environments may expose ``Scripts/python.exe`` as a
    launcher (``py.exe``) which creates the real interpreter as a child. Window
    creation flags passed to that launcher do not reliably reach the child, so
    invoke ``sys._base_executable`` directly and preserve venv semantics with
    ``__PYVENV_LAUNCHER__``.
    """
    resolved_command = [str(part) for part in command]
    if windows is None:
        windows = os.name == "nt"
    if not windows or getattr(sys, "frozen", False) or not resolved_command:
        return resolved_command

    launcher = Path(executable or sys.executable)
    base = Path(base_executable or getattr(sys, "_base_executable", launcher))
    if _same_path(Path(resolved_command[0]), launcher) is False:
        return resolved_command
    if not base.is_file() or _same_path(base, launcher):
        return resolved_command

    env["__PYVENV_LAUNCHER__"] = str(launcher)
    return [str(base), *resolved_command[1:]]


__all__ = ["HEADLESS_PROCESS_ENV_VAR", "resolve_python_command"]
