# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Content gate for the published Long Horizon workflow script.

Only a script whose bytes match the workflow shipped in this package receives
host capabilities. Byte-identical copies (the user's installed built-in skill,
or an inline script materialised into the run directory) pass; any edited copy
does not. This is a capability gate, not a sandbox for in-process Python.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

SKILL_NAME = "long-horizon-coding"

_PUBLISHED_WORKFLOW = (
    Path(__file__).resolve().parents[2]
    / "resources" / "agent" / "workspace" / "skills" / "workswarm-builtin"
    / "references" / "capabilities" / SKILL_NAME / "scripts" / "workflow.py"
)


def published_workflow_path() -> Path:
    """Return the packaged workflow script of the built-in skill."""
    return _PUBLISHED_WORKFLOW


def _normalized_digest(data: bytes) -> str:
    # Checkouts may convert line endings; compare the LF form like the
    # built-in skill upgrade logic does.
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


@lru_cache(maxsize=1)
def published_workflow_digest() -> str:
    """Return the normalized SHA-256 of the packaged workflow script."""
    return _normalized_digest(_PUBLISHED_WORKFLOW.read_bytes())


def script_digest(path: str | Path) -> str | None:
    """Return the normalized SHA-256 of ``path``, or ``None`` when unreadable."""
    try:
        return _normalized_digest(Path(path).read_bytes())
    except OSError:
        return None


def is_published_workflow(path: str | Path | None) -> bool:
    """Return whether ``path`` holds exactly the published workflow script.

    Args:
        path: Script path from the SwarmFlow run handle.

    Returns:
        ``True`` only when the file exists and its normalized content digest
        equals the packaged workflow's digest.
    """
    if not path:
        return False
    digest = script_digest(path)
    if digest is None:
        return False
    try:
        return digest == published_workflow_digest()
    except OSError:
        return False


__all__ = [
    "SKILL_NAME",
    "is_published_workflow",
    "published_workflow_digest",
    "published_workflow_path",
    "script_digest",
]
