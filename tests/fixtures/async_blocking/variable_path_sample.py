# ruff: noqa
"""Fixture: Path methods on a variable must be detected by method name."""

from __future__ import annotations

from pathlib import Path


async def variable_path(path: Path) -> str:
    """Call a Path method on a variable; matched by method name."""
    return path.read_text(encoding="utf-8")
