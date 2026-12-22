# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared fallback pattern for pip-mutating shell commands.

Kept in a lightweight standalone module so both ``pip_env`` and
``command_tools`` can share the exact same pattern even when importing
``pip_env`` itself fails (command_tools' fail-closed fallback path).
"""

from __future__ import annotations

import re

# Optional global pip options (flags, ``--opt=value``, or ``--opt value``)
# that may appear between the executable and the pip subcommand.
_PIP_FALLBACK_GLOBAL_OPTS = (
    r"(?:--?[A-Za-z0-9][A-Za-z0-9-]*(?:=\S+)?"
    r"(?:\s+(?!--?)[^\s-]\S*)?\s+)*"
)

# Common launchers that wrap the real command: cmd /c, powershell -Command,
# bash/sh -c, env, sudo, exec (possibly nested).
_WRAPPER_PREFIX = (
    r"(?:(?:cmd(?:\.exe)?\s+(?:\S+\s+)*?/[ck]\s+"
    r"|(?:powershell|pwsh)(?:\.exe)?\s+(?:-[A-Za-z]+\s+)*-(?:command|c)\s+"
    r"|(?:bash|sh|zsh|dash|ksh)(?:\.exe)?\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*c\s+"
    r"|(?:env|sudo|exec)(?:\.exe)?\s+(?:[^\s;&|]+\s+)*?"
    r")['\"]?\s*)*"
)

FALLBACK_PIP_MUTATION_RE = re.compile(
    r"(?i)(?:^|[;&|\n\r])\s*"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    + _WRAPPER_PREFIX
    + r"(?:"
    r"(?:pip3?(?:\.\d+)?(?:\.exe)?|pip(?:\.exe)?)\s+"
    + _PIP_FALLBACK_GLOBAL_OPTS
    + r"(?:install|uninstall)\b"
    r"|(?:python3?(?:\.\d+)?(?:\.exe)?|py|python(?:\.exe)?)\s+"
    r"(?:(?:-[XW]\s+\S+|-[\w.-]+)\s+)*-m\s+pip\s+"
    + _PIP_FALLBACK_GLOBAL_OPTS
    + r"(?:install|uninstall)\b"
    r"|uv\s+pip\s+(?:install|uninstall|sync)\b"
    r")"
)
